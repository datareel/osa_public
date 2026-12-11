# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Toxicity score (design rule 11/02): how likely a stock is to be a dilution / pump-and-dump name that should never be held
overnight. 0 (clean) to 100 (toxic), from what a list row already carries (the Finviz / SIP fields) and the
news text we have for it:

  price        under $1 +25, under $2 +15, under $5 +5
  market cap   under $50M +20, under $300M +10 (unknown: nothing); under $5M +10 more (11/02 WETO $0.9M)
  52 week high the price under 5 % of it +10 (a collapse / reverse split history; WETO 0.86 vs 143)
  EPS          negative trailing EPS with the price under $1 +10; negative and larger than the price +30
  split        a reverse split in the last 12 months +15 (Last_Split_Date / _Factor, e.g. Yahoo's '1:100'); no
               split data and the price under 1 % of the 52 week high: +10 'reverse split likely'
  float        under 2M shares +5
  move         the day's / session's gain 100 %+ +15, 50 %+ +10 (a parabolic move is where offerings land)
  country      a non-US company (Country column, when present) +10
  china        a China small cap (china_small_cap(): China / Hong Kong / Macau by the Country column or the EDGAR
               business address, incl. Cayman / BVI holding companies operating there; market cap under $300M or
               unknown) +40 (tox_points_china_small_cap; design rule 11/02: "Chinese stocks mostly all toxic garbage" -
               a China small cap with positive EPS bought at 0.97 was 0.09 the next morning). Nothing on the score
               ever lowers it: positive EPS, fundamentals or the product never offset it (no input subtracts).
  short float  30 %+ +5
  news words   an offering / registered direct / ATM / private placement / warrants / dilution +40,
               a reverse split / delisting or Nasdaq notice / going concern +30, bankruptcy / chapter 11 +50
               (each group counts once)

toxicity_day_only (paper): a stock at or over toxicity_threshold is a day trade only: the night trader never buys
it, and nothing the day trader holds is carried (it flattens at flatten_at / ext_flatten_at as always). The score
and its reasons are recorded on the list rows (Toxicity, Toxicity_Reasons), in Tech_Reasons and on the trader's
entry_levels and refused lines. Pure: no fetch, never raises.
"""
from __future__ import annotations

import csv
import math
import re

NEWS_WORDS = (
    (50, 'bankruptcy', re.compile(r'\b(bankrupt\w*|chapter\s*11|chapter\s*7)\b', re.I)),
    (40, 'dilution', re.compile(r'\b(offering|registered direct|at[- ]the[- ]market|ATM program|private placement|'
                                r'warrants?|dilut\w*|shelf registration|S-1|F-1|S-3|F-3|424B\d?)\b', re.I)),
    (30, 'listing risk', re.compile(r'\b(reverse (stock )?split|delist\w*|deficiency notice|minimum bid|'
                                    r'nasdaq notice|non-?compliance|going concern)\b', re.I)),
)
TEXT_KEYS = ('News_Hot_Title', 'News_Title', 'News_Headline', 'Headline', 'title', 'Reasons', 'News')
COLUMNS = ['Toxicity', 'Toxicity_Reasons']


def _num(v):
    try:
        x = float(str(v).replace(',', '').replace('%', '')) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None
    return None if x is None or math.isnan(x) else x


def _pct(v):
    """A gain as percent: 0.29 and 29 both mean +29 % (list rows carry fractions, some carry percents)."""
    x = _num(v)
    if x is None:
        return None
    return x * 100 if abs(x) <= 5 and '%' not in str(v) else x


def _high52(row: dict, price):
    """The 52 week high: High_52W (a price) or High52_Pct (Finviz: the price's distance from it, -0.99 = 99 % under)."""
    hi = _num(row.get('High_52W'))
    if hi and hi > 0:
        return hi
    pct = _num(row.get('High52_Pct'))
    if pct is not None and price:
        pct = pct / 100 if abs(pct) > 1.5 else pct
        if -1 < pct <= 0:
            return price / (1 + pct)
    return None


def reverse_split(row: dict, today=None):
    """('', None) | ('reverse split <date> <factor>', date) when Last_Split_Date is within 12 months and the factor
    is a reverse one ('1:100', '1-for-100'); ('?', None) when there is no split data."""
    import datetime
    d, f = str(row.get('Last_Split_Date') or '').strip(), str(row.get('Last_Split_Factor') or '').strip()
    if not d or d.lower() in ('nan', 'none'):
        return '?', None
    try:
        day = datetime.date.fromisoformat(d[:10])
    except ValueError:
        return '?', None
    m = re.match(r'^\s*([\d.]+)\s*(?::|/|-for-|for)\s*([\d.]+)\s*$', f, re.I)
    if not m or float(m.group(1)) >= float(m.group(2)):
        return '', None
    today = today or datetime.date.today()
    if 0 <= (today - day).days <= 365:
        return f"reverse split {day} {f}", day
    return '', None


# the weights of the inputs added 11/02 (WETO), each a trade setting (tox_points_<name>, settings_catalog.py)
DEFAULT_POINTS = {'cap_5m': 10, 'high52': 10, 'neg_eps': 10, 'reverse_split': 15, 'split_likely': 10,
                  'eps_over_price': 30, 'unknown': 60, 'hard_flag': 60, 'china_small_cap': 40}

# ---- China small caps (design rule 11/02) ----
CHINA_NAMES = ('china', 'hong kong', 'macau', 'macao', "people's republic of china", 'prc')
CHINA_CODES = ('CN', 'HK', 'CHN', 'HKG')    # never 'MO' (Missouri on EDGAR): Macau by its name
EDGAR_CHINA_CODES = ('F4', 'K3')            # EDGAR state / country codes: F4 China, K3 Hong Kong (Macau: by its name)
OFFSHORE_NAMES = ('cayman islands', 'british virgin islands', 'virgin islands, british', 'bvi', 'bermuda')
CHINA_CAP_MAX = 300e6
CHINA_FIELDS = ('Country', 'EDGAR_Business_Country', 'EDGAR_Mail_Country')


def _is_china(value, edgar: bool = False) -> bool:
    """A country value naming China / Hong Kong / Macau: the name, ISO codes CN / HK (a Country column), EDGAR's F4 / K3
    (an EDGAR field, where two letters are a US state)."""
    v = str(value or '').strip()
    if not v or v.lower() in ('nan', 'none', 'null', '-'):
        return False
    if v.upper() in (EDGAR_CHINA_CODES if edgar else CHINA_CODES):
        return True
    return v.lower() in CHINA_NAMES or any(n in v.lower() for n in ('china', 'hong kong', 'macau', 'macao'))


def china_where(row: dict) -> str:
    """'' or why the company is a China / Hong Kong / Macau company: the Country column (Finviz / Yahoo) or the EDGAR
    business / mailing address (EDGAR_Business_Country, EDGAR_Mail_Country: tox_flags.edgar_pull). A Cayman / BVI /
    Bermuda holding company (Country or EDGAR_Inc_State) counts when its address is in China / Hong Kong / Macau."""
    row = row or {}
    hits = [f"{k} {row.get(k)}" for k in CHINA_FIELDS if _is_china(row.get(k), edgar=k.startswith('EDGAR_'))]
    if not hits:
        return ''
    inc = ' '.join(str(row.get(k) or '') for k in ('Country', 'EDGAR_Inc_State')).lower()
    off = next((n for n in OFFSHORE_NAMES if n in inc), '')
    return (f"{off.title()} holding, " if off else '') + ', '.join(hits)


def market_cap(row: dict):
    """The market cap in dollars (Finviz exports carry millions), None when unknown."""
    cap = _num((row or {}).get('Market_Cap'))
    if cap is None or cap <= 0:
        return None
    return cap * 1e6 if cap < 1e5 else cap


def china_small_cap(row: dict) -> str:
    """'' or why the row is a China small cap: china_where() and a market cap under $300M (unknown counts as small:
    a large cap always has one). EPS, fundamentals and the product are not looked at - they never clear it."""
    try:
        where = china_where(row)
        if not where:
            return ''
        cap = market_cap(row)
        if cap is not None and cap >= CHINA_CAP_MAX:
            return ''
        return f"China small cap ({where}; market cap {'unknown' if cap is None else f'${cap / 1e6:.0f}M'})"
    except Exception:          # noqa: BLE001
        return ''


def points_from(settings) -> dict:
    """{name: points} from a TradeSettings' tox_points_<name> fields (the defaults for what it lacks)."""
    return {k: float(getattr(settings, f"tox_points_{k}", v) if settings is not None else v)
            for k, v in DEFAULT_POINTS.items()}


def components(row: dict, text: str = '', today=None, points: dict | None = None) -> list:
    """[(name, points, reason)] of the score's inputs (the soft components; tox_flags.py adds the hard flags)."""
    pts = {**DEFAULT_POINTS, **(points or {})}
    hits = []

    def add(name, p, why):
        if p:
            hits.append((name, p, why))
    price = _num(row.get('Price')) or _num(row.get('Close')) or _num(row.get('Reference_Price'))
    if price is not None and price > 0:
        for lim, p in ((1, 25), (2, 15), (5, 5)):
            if price < lim:
                add('price', p, f"price under ${lim}")
                break
    cap = _num(row.get('Market_Cap'))
    if cap is not None and cap > 0:
        cap = cap * 1e6 if cap < 1e5 else cap         # Finviz exports carry millions
        if cap < 50e6:
            add('market_cap', 20, 'market cap under $50M')
            if cap < 5e6:
                add('cap_5m', pts['cap_5m'], 'market cap under $5M')
        elif cap < 300e6:
            add('market_cap', 10, 'market cap under $300M')
    fl = _num(row.get('Float_Shares')) or _num(row.get('Shares_Float'))
    if fl is not None and 0 < fl:
        fl = fl * 1e6 if fl < 1e4 else fl
        if fl < 2e6:
            add('float', 5, 'float under 2M')
    hi = _high52(row, price) if price else None
    if hi and price and price < 0.05 * hi:
        add('high52', pts['high52'], f"price {100 * price / hi:.1f}% of the 52w high")
    eps = _num(row.get('EPS_TTM'))
    if eps is not None and eps < 0 and price is not None and 0 < price < 1:
        add('neg_eps', pts['neg_eps'], 'negative EPS under $1')
    if eps is not None and eps < 0 and price and abs(eps) > price:
        add('eps_over_price', pts['eps_over_price'], f"EPS {eps:g} larger than the price")
    split, _ = reverse_split(row, today)
    if split and split != '?':
        add('reverse_split', pts['reverse_split'], split)
    elif split == '?' and hi and price and price < 0.01 * hi:
        add('split_likely', pts['split_likely'], 'reverse split likely (52w high)')
    gains = [g for g in (_pct(row.get('Gainer_Change')), _pct(row.get('Change')), _num(row.get('Runner_Gain_Pct')))
             if g is not None]
    move = max(gains) if gains else None
    if move is not None and move >= 50:
        add('move', 15 if move >= 100 else 10, f"up {move:.0f}%")
    country = str(row.get('Country') or '').strip()
    if country.lower() in ('nan', 'none', 'null', '-'):    # a CSV's empty cell read back: unknown, not foreign
        country = ''
    if country and country.upper() not in ('USA', 'US', 'UNITED STATES'):
        add('non_us', 10, f"non-US ({country})")
    china = china_small_cap(row)
    if china:
        add('china_small_cap', pts['china_small_cap'], china)
    sf = _pct(row.get('Short_Percent_Of_Float')) if row.get('Short_Percent_Of_Float') not in (None, '') else None
    if sf is not None and sf >= 30:
        add('short_float', 5, f"short float {sf:.0f}%")
    words = ' '.join([str(text or '')] + [str(row.get(k) or '') for k in TEXT_KEYS])
    for p, name, rx in NEWS_WORDS:
        m = rx.search(words)
        if m:
            add(f"news_{name.replace(' ', '_')}", p, f"news: {name} ({m.group(0)})")
    return hits


def score(row: dict, text: str = '', today=None, points: dict | None = None) -> tuple[int, list]:
    """(0-100, [reasons]) for a list row (or any dict with the same column names) and extra news text."""
    try:
        hits = components(row, text, today, points)
        return max(0, min(100, int(sum(p for _, p, _ in hits)))), [w for _, _, w in hits]
    except Exception:          # noqa: BLE001 - a score must never stop a trade decision
        return 0, []


def annotate(row: dict, text: str = '') -> dict:
    """The row with Toxicity / Toxicity_Reasons (and the score named in Tech_Reasons when it is not 0)."""
    tox, why = score(row, text)
    out = {**row, 'Toxicity': tox, 'Toxicity_Reasons': '; '.join(why)}
    if tox:
        tag = f"toxicity {tox}" + (f" ({', '.join(why)})" if why else '')
        prev = str(row.get('Tech_Reasons') or '').strip()
        if 'toxicity ' not in prev:
            out['Tech_Reasons'] = f"{prev}; {tag}" if prev else tag
    return out


def day_only(settings, tox) -> bool:
    """True when toxicity_day_only is on and the score is at or over toxicity_threshold."""
    return bool(getattr(settings, 'toxicity_day_only', False)) and tox is not None and \
        float(tox) >= float(getattr(settings, 'toxicity_threshold', 60) or 60)


def lookup(paths_list) -> dict:
    """{ticker: row} from the list files given (the newest first wins): the night trader's view of a stock's
    fields. Missing / unreadable files are skipped."""
    out = {}
    for p in paths_list:
        try:
            with open(p, newline='', encoding='utf-8') as fh:
                for r in csv.DictReader(fh):
                    t = (r.get('Ticker') or '').strip().upper()
                    if t and t not in out:
                        out[t] = r
        except (OSError, csv.Error, UnicodeDecodeError):
            continue
    return out
