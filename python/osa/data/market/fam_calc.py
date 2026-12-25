# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA's own company ratios, the EPS context flag and the A219 FAM score (the reference engine's fam_calc).

Every value is computed from RAW items only: the statement lines of the SEC EDGAR XBRL company facts (income, revenue,
operating cash flow, capital spending, D&A, stock comp, impairment, equity, debt, cash, shares) and OSA's own daily
bars (the price, the 52 week range), plus the raw counts of the company profile (shares outstanding, revenue, net
income). A vendor's pre-computed ratio is never read, not even as an input: CalcInputs has no field for one. Vendor
ESTIMATES (the forward EPS, the analyst target and recommendation) may feed a derived flag or score but are never shown.

A411: by default (drives False) the cache row keeps the profile's score (the plans read it) and its checks gain the
OSA_Calc column; OSA's own score is in osa_calc.score. The toxic re-grade, the EPS flag and the OSA_* values are
written either way.

NOTICE: Rules based estimate from public market data. It is not financial advice."""
import copy
import math

from .fam_fund import _day_num, _duration_facts, _instant_at, _latest_instant, _report_form, _tag_values, commas, \
    edgar_profile, fixed, iso_day, number

NAN = float("nan")


def _fin(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _f2(v):
    return fixed(v, 2)


def _p1(v):
    return fixed(v * 100.0, 1) + "%"


def _p0(v):
    return fixed(v * 100.0, 0) + "%"


def big(v):
    """1.23T, 4.56B, 7.89M (sign kept)"""
    for lim, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= lim:
            return commas(fixed(v / lim, 2)) + suf
    return commas(fixed(v, 0))


def _round_to(x, d):
    if not _fin(x):
        return x
    return float("%.*f" % (d, x))


def _num_field(o, k):
    if not isinstance(o, dict) or k not in o:
        return NAN
    v = number(o[k])
    return NAN if v is None else v


def _dnum(s):
    return _day_num(s)


# ---- the tags (us-gaap first, then IFRS)
NI = ["NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent",
      "ProfitLoss"]
REV = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
       "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"]
GP = ["GrossProfit"]
COGS = ["CostOfRevenue", "CostOfGoodsAndServicesSold"]
OPINC = ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"]
OCF = ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
       "CashFlowsFromUsedInOperatingActivities"]
CAPEX = ["PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
         "PaymentsToAcquireProductiveAssets"]
DA = ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
      "DepreciationAndAmortisationExpense", "Depreciation"]
SBC = ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"]
IMPAIR = ["AssetImpairmentCharges", "GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss",
          "ImpairmentOfIntangibleAssetsExcludingGoodwill", "ImpairmentOfLongLivedAssetsHeldForUse"]
RESTRUCT = ["RestructuringCharges"]
EPS = ["EarningsPerShareDiluted", "EarningsPerShareBasic", "BasicAndDilutedEarningsLossPerShare"]
EQUITY = ["StockholdersEquity", "EquityAttributableToOwnersOfParent",
          "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"]
CASH = ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"]
STINV = ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
         "OtherShortTermInvestments"]
DEBT_ANY = ["LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings",
            "ConvertibleNotesPayable", "ConvertibleNotesPayableCurrent", "ConvertibleDebtNoncurrent",
            "LongTermDebtAndCapitalLeaseObligations", "SeniorNotes", "NotesPayable", "LineOfCredit",
            "Borrowings", "NoncurrentBorrowings", "CurrentBorrowings"]
CRYPTO = ["CryptoAssetFairValue", "CryptoAssetFairValueNoncurrent"]
SHARE_COUNTS = ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"]


class Quarter:
    __slots__ = ("end", "val")

    def __init__(self, end, val):
        self.end, self.val = end, val


def _quarters_of_tag(facts, tag, unit):
    by = {}   # (start, end) -> the newest filing
    for f in _duration_facts(facts, tag, unit):
        k = (f[0], f[1])
        if k not in by or f[2] >= by[k][2]:
            by[k] = f
    items = [by[k] for k in sorted(by)]
    q = {}   # end -> (value, filed): 3 month facts first
    for f in items:
        n = _dnum(f[1]) - _dnum(f[0])
        if 80 <= n <= 100:
            if f[1] not in q or f[2] > q[f[1]][1]:
                q[f[1]] = (f[3], f[2])
    # a year-to-date fact less the one a quarter shorter (same start): the quarter in between
    for b in items:
        lb = _dnum(b[1]) - _dnum(b[0])
        if lb <= 100 or lb > 380 or b[1] in q:
            continue
        for a in items:
            la, gap = _dnum(a[1]) - _dnum(a[0]), _dnum(b[1]) - _dnum(a[1])
            if la < 80 or abs(_dnum(a[0]) - _dnum(b[0])) > 10 or gap < 80 or gap > 100:
                continue
            q[b[1]] = (b[3] - a[3], b[2])
            break
    return [Quarter(e, q[e][0]) for e in sorted(q)]


def _chain_of(qs):
    """the newest chain of consecutive quarters (newest first)"""
    c = []
    if not qs:
        return c
    c.append(qs[-1])
    for i in range(len(qs) - 2, -1, -1):
        gap = _dnum(c[-1].end) - _dnum(qs[i].end)
        if gap < 80:
            continue
        if gap > 100:
            break
        c.append(qs[i])
    return c


def _annuals_of(facts, tags, unit):
    """the newest annual values (350-380 days), newest first"""
    for tag in tags:
        a = {}
        for f in _duration_facts(facts, tag, unit):
            n = _dnum(f[1]) - _dnum(f[0])
            if n < 350 or n > 380:
                continue
            if f[1] not in a or f[2] >= a[f[1]][1]:
                a[f[1]] = (f[3], f[2])
        if not a:
            continue
        return [Quarter(e, a[e][0]) for e in sorted(a, reverse=True)]
    return []


def quarters_of(facts, tags, unit="USD"):
    """the quarters of the first tag that has any (sorted by end; the newest filing of a period wins)"""
    best = []
    for t in tags:
        q = _quarters_of_tag(facts, t, unit)
        if q and (not best or q[-1].end > best[-1].end):
            best = q
    return best


def ttm_back(facts, tags, back, unit="USD"):
    """(value, end): the sum of the 4 consecutive quarters ending `back` quarters before the newest; NaN without 4
    consecutive quarters. A filer with annual reports only: its newest annual value (back 0; back 4: the one before)"""
    c = _chain_of(quarters_of(facts, tags, unit))
    ann = _annuals_of(facts, tags, unit)
    if len(c) >= back + 4 and (not ann or c[0].end >= ann[0].end):
        s = 0.0
        for i in range(back, back + 4):
            s += c[i].val
        return s, c[back].end
    if ann and (len(c) < 4 or ann[0].end > c[0].end):
        k = 0 if back == 0 else 1 if back == 4 else 99
        if k < len(ann):
            return ann[k].val, ann[k].end
    return NAN, ""


def _split_since(splits, filed):
    """today's shares for one share when `filed` was written: every split since"""
    k = 1.0
    for d, r in splits:
        if r > 0 and d > filed:
            k *= r
    return k


def _on_todays_shares(facts, splits):
    """A411: the per share and share count facts alone, each on today's shares"""
    out = {"facts": {}}
    if not isinstance(facts, dict) or not isinstance(facts.get("facts"), dict):
        return out
    for tax in ("us-gaap", "ifrs-full"):
        src = facts["facts"].get(tax)
        if not isinstance(src, dict):
            continue
        for tags, per_share in ((EPS, True), (SHARE_COUNTS, False)):
            for tag in tags:
                if tag not in src:
                    continue
                node = copy.deepcopy(src[tag])
                units = node.get("units") if isinstance(node, dict) else None
                if isinstance(units, dict):
                    for rows in units.values():
                        if not isinstance(rows, list):
                            continue
                        for r in rows:
                            v = r.get("val") if isinstance(r, dict) else None
                            if not isinstance(v, (int, float)) or isinstance(v, bool):
                                continue
                            fd = r.get("filed", "")
                            k = _split_since(splits, fd if isinstance(fd, str) else "")
                            if k != 1:
                                r["val"] = float(v) / k if per_share else float(v) * k
                out["facts"].setdefault(tax, {})[tag] = node
    return out


def _foreign_filer(facts):
    """A411: the newest report of the company is a foreign filer's (20-F / 40-F)"""
    if not isinstance(facts, dict) or not isinstance(facts.get("facts"), dict):
        return False
    filed, form = "", ""
    for tax in facts["facts"].values():
        for tag in ("EntityCommonStockSharesOutstanding", "Assets", "StockholdersEquity", "EquityAttributableToOwnersOfParent",
                    "Equity", "NetIncomeLoss", "ProfitLoss"):
            if not isinstance(tax, dict) or tag not in tax or not isinstance(tax[tag], dict) or "units" not in tax[tag]:
                continue
            units = tax[tag]["units"]
            for u in (units.values() if isinstance(units, dict) else units if isinstance(units, list) else []):
                for r in (u if isinstance(u, list) else []):
                    f = r.get("form", "") if isinstance(r, dict) else ""
                    d = r.get("filed", "") if isinstance(r, dict) else ""
                    if _report_form(f) and d > filed:
                        filed, form = d, f
    return form.startswith("20-F") or form.startswith("40-F")


class CalcInputs:
    def __init__(self):
        self.facts = None                # the EDGAR companyfacts answer (None: none)
        self.today = 0
        self.price = None                # OSA's last daily close (else the profile's last price)
        self.price_from = ""
        self.high_52w = self.low_52w = None
        self.bar_days = 0
        self.splits = []                 # (ex date, new shares per old), oldest first
        self.industry = ""
        self.profile_shares = self.profile_revenue = self.profile_net_income = None
        # vendor / analyst ESTIMATES: used inside a derived flag or score only, never shown
        self.forward_eps_estimate = self.target_mean_estimate = self.recommendation_estimate = None


def calc_inputs(facts, today, bars_1d, info, row):
    """The inputs of one company: OSA's daily bars [[date, o, h, l, c, v], ...] (None: none), the raw keys of the
    profile and the estimates of the cache row"""
    c = CalcInputs()
    c.facts = facts if isinstance(facts, dict) else None
    c.today = today
    if isinstance(bars_1d, list) and bars_1d:
        n = len(bars_1d)
        lo_i = n - 252 if n > 252 else 0
        hi = lo = close = NAN
        days = 0
        for i in range(lo_i, n):
            b = bars_1d[i]
            if not isinstance(b, list) or len(b) < 5:
                continue
            h, l, cl = number(b[2]), number(b[3]), number(b[4])
            if h is None or l is None or cl is None:
                continue
            hi = max(hi, h) if _fin(hi) else h
            lo = min(lo, l) if _fin(lo) else l
            close = cl
            days += 1
        if _fin(close):
            c.price, c.price_from, c.high_52w, c.low_52w, c.bar_days = close, "OSA daily bars", hi, lo, days
    if c.price is None:
        p = _num_field(info, "currentPrice")
        if not _fin(p):
            p = _num_field(row, "Price")
        if _fin(p):
            c.price, c.price_from = p, "company profile"

    def opt(v):
        return v if _fin(v) else None
    if isinstance(row, dict) and isinstance(row.get("Industry"), str):
        c.industry = row["Industry"]
    c.profile_shares = opt(_num_field(info, "sharesOutstanding"))
    c.profile_revenue = opt(_num_field(info, "totalRevenue"))
    if c.profile_revenue is None:
        c.profile_revenue = opt(_num_field(row, "Total_Revenue"))
    c.profile_net_income = opt(_num_field(info, "netIncomeToCommon"))
    c.target_mean_estimate = opt(_num_field(row, "Target_Mean"))
    c.recommendation_estimate = opt(_num_field(row, "Recommendation_Mean"))
    c.forward_eps_estimate = opt(_num_field(row, "Forward_EPS"))
    return c


# the EPS context flag weights (points of the 5 point "EPS (ttm)" check)
FLAG_WEIGHTS = {"loss, cash positive": 4, "one-time charge": 3, "growth stage, funded": 3, "loss, funded": 2,
                "new listing, limited history": 1, "loss, cash flow unknown": 1, "loss, burning cash": 0}


def _trend_step(trend):
    """the trend's step on those points (capped at 4: a loss never earns the profitable 5)"""
    return {"turning profitable": 2, "losses narrowing": 1, "loss widening": -1, "deteriorating": -1}.get(trend, 0)


def osa_calc(c):
    """{"values": {OSA_*: number}, "texts": {key: words}, "inputs": [...], "not_computable": {ratio: why},
    "eps": {"points", "flag", "trend", "badges", "why", "label"}, "filings": bool}"""
    values, texts, inputs, nc = {}, {}, [], {}

    def put(k, v):
        if _fin(v):
            values[k] = v
    stale = iso_day(c.today - 457)        # the balance sheet: a foreign filer has one a year
    stale_ttm = iso_day(c.today - 200)    # A411: the trailing 12 months end with a quarter 200 days old at most
    f = c.facts if c.facts is not None else {}
    shares_f = _on_todays_shares(f, c.splits)
    foreign = _foreign_filer(f)
    bank = "Bank" in c.industry

    def ttm(tags, back=0, unit="USD"):
        v, e = ttm_back(f if unit == "USD" else shares_f, tags, back, unit)
        if back == 0 and (not e or e < stale_ttm):
            return NAN, ""
        return v, e

    # ---- the filings
    ni, ni_end = ttm(NI)
    rev, rev_end = ttm(REV)
    ocf, ocf_end = ttm(OCF)
    capex, capex_end = ttm(CAPEX)
    op, op_end = ttm(OPINC)
    da, da_end = ttm(DA)
    sbc, restruct = ttm(SBC)[0], ttm(RESTRUCT)[0]
    gp, cogs = ttm(GP)[0], ttm(COGS)[0]
    impair = NAN
    for t in IMPAIR:
        v = ttm([t])[0]
        if _fin(v) and (not _fin(impair) or v > impair):
            impair = v
    filings = _fin(ni) or _fin(rev) or _fin(ocf)
    eps_q = NAN if foreign else ttm(EPS, 0, "USD/shares")[0]
    eps_prev = ttm_back(shares_f, EPS, 1, "USD/shares")[0] if _fin(eps_q) else NAN
    eps_year = ttm_back(shares_f, EPS, 4, "USD/shares")[0] if _fin(eps_q) else NAN
    rev_year = ttm_back(f, REV, 4, "USD")[0] if _fin(rev) else NAN
    eps_quarters = _chain_of(quarters_of(shares_f, EPS, "USD/shares")) if _fin(eps_q) else []
    # the balance sheet: the newest one, under 457 days old
    assets_v, bs = _latest_instant(f, ("Assets",), stale)

    def at(tags):
        return NAN if not bs else _instant_at(f, tags, bs)
    equity, cur_a, cur_l, cash, stinv = at(EQUITY), at(["AssetsCurrent"]), at(["LiabilitiesCurrent"]), at(CASH), at(STINV)
    crypto = at(CRYPTO)
    debt, debt_none = NAN, False
    if c.facts is not None:
        p = edgar_profile(f, c.today)
        if _fin(p.get("totalDebt")):
            debt = float(p["totalDebt"])
        if not _fin(debt) and bs:
            anyd = False
            for t in DEBT_ANY:
                v = _tag_values(f, t, False, True)
                if v and max(v) >= stale:
                    anyd = True
            if not anyd:
                debt, debt_none = 0.0, True
    # shares: the cover page count (every class of the newest filing), else the newest diluted weighted count, else
    # the profile's count
    shares, shares_from = NAN, ""
    dei = f.get("facts", {}).get("dei") if isinstance(f.get("facts"), dict) else None
    if not foreign and isinstance(dei, dict) and "EntityCommonStockSharesOutstanding" in dei:
        u = dei["EntityCommonStockSharesOutstanding"].get("units")
        if isinstance(u, dict) and "shares" in u:
            best_filed, best_accn = "", ""
            for r in u["shares"]:
                if isinstance(r.get("filed"), str) and r["filed"] > best_filed:
                    best_filed, best_accn = r["filed"], r.get("accn", "")
            if best_filed and best_filed >= stale:
                s = 0.0
                for r in u["shares"]:
                    if r.get("accn", "") == best_accn and _fin(r.get("val")):
                        s += r["val"]
                if s > 0:
                    shares = s * _split_since(c.splits, best_filed)
                    shares_from = "SEC filing cover (shares outstanding)"
    if not foreign and not _fin(shares):
        e = ""
        for t in SHARE_COUNTS:
            for x in _duration_facts(shares_f, t, "shares"):
                n = _dnum(x[1]) - _dnum(x[0])
                if 80 <= n <= 100 and x[1] >= stale and x[1] > e:
                    e, shares = x[1], x[3]
        if _fin(shares):
            shares_from = "SEC filing (weighted shares, newest quarter)"
    if not _fin(shares) and c.profile_shares is not None:
        shares, shares_from = c.profile_shares, "company profile (shares outstanding)"
    if not _fin(ni) and c.profile_net_income is not None:
        ni = c.profile_net_income
        inputs.append("net income: company profile (trailing 12 months)")
    if not _fin(rev) and c.profile_revenue is not None:
        rev = c.profile_revenue
        inputs.append("revenue: company profile (trailing 12 months)")
    if filings:
        inputs.append("SEC XBRL company facts: trailing 12 months to " + (ni_end if ni_end else rev_end) +
                      ("" if not bs else ", balance sheet " + bs))
    if shares_from:
        inputs.append("shares: " + shares_from)
    if c.price is not None:
        inputs.append("price: " + c.price_from)
    if c.bar_days:
        inputs.append("52 week range: OSA daily bars (%d sessions)" % c.bar_days)

    # ---- the values
    price = c.price if c.price is not None else NAN
    eps = eps_q if _fin(eps_q) else (ni / shares if _fin(ni) and _fin(shares) and shares > 0 else NAN)
    put("OSA_EPS_TTM", _round_to(eps, 4) if _fin(eps) else NAN)
    put("OSA_Net_Income_TTM", ni)
    put("OSA_Revenue_TTM", rev)
    put("OSA_Operating_Income_TTM", op)
    put("OSA_Operating_Cash_Flow_TTM", ocf)
    if bank:   # deposits and loans run through a bank's operating cash flow
        ocf = NAN
        for k in ("OSA_Free_Cash_Flow_TTM", "OSA_FCF_Margin", "OSA_FCF_Yield", "OSA_Runway_Months", "OSA_Debt_To_Equity"):
            texts[k] = "n/a (a bank)"
    fcf = ocf - capex if _fin(ocf) and _fin(capex) and ocf_end == capex_end else NAN
    put("OSA_Free_Cash_Flow_TTM", fcf)
    ebitda = op + da if _fin(op) and _fin(da) and op_end == da_end else NAN
    put("OSA_EBITDA_TTM", ebitda)
    cash_all = cash + (stinv if _fin(stinv) else 0.0) if _fin(cash) else NAN
    put("OSA_Cash", cash_all)
    put("OSA_Debt", debt)
    put("OSA_Equity", equity)
    put("OSA_Shares", shares)
    put("OSA_Digital_Assets", crypto)
    if debt_none:
        texts["OSA_Debt"] = "none reported"
    if _fin(rev) and rev > 0:
        if _fin(gp):
            put("OSA_Gross_Margin", gp / rev)
        elif _fin(cogs):
            put("OSA_Gross_Margin", (rev - cogs) / rev)
        if _fin(op):
            put("OSA_Operating_Margin", op / rev)
        if _fin(ni):
            put("OSA_Net_Margin", ni / rev)
        if _fin(fcf):
            put("OSA_FCF_Margin", fcf / rev)
    if _fin(rev) and _fin(rev_year) and rev_year > 0:
        put("OSA_Revenue_Growth", rev / rev_year - 1)
    if _fin(ni) and _fin(equity):
        if equity > 0:
            put("OSA_ROE", ni / equity)
        else:
            texts["OSA_ROE"] = "n/a (negative equity)"
    if _fin(ni) and _fin(assets_v) and assets_v > 0:
        put("OSA_ROA", ni / assets_v)
    if _fin(debt) and _fin(equity) and not bank:
        if equity > 0:
            put("OSA_Debt_To_Equity", debt / equity)
        else:
            texts["OSA_Debt_To_Equity"] = "n/a (negative equity)"
    if _fin(cur_a) and _fin(cur_l) and cur_l > 0:
        put("OSA_Current_Ratio", cur_a / cur_l)
    if _fin(cash_all) and _fin(debt) and debt > 0:
        put("OSA_Cash_To_Debt", cash_all / debt)
    cap = price * shares if _fin(price) and _fin(shares) else NAN
    put("OSA_Market_Cap", cap)
    ev = cap + debt - cash_all if _fin(cap) and _fin(debt) and _fin(cash_all) else NAN
    put("OSA_Enterprise_Value", ev)
    if _fin(ev) and _fin(ebitda):
        if ebitda > 0:
            put("OSA_EV_EBITDA", ev / ebitda)
        else:
            texts["OSA_EV_EBITDA"] = "n/a (negative EBITDA)"
    if _fin(price) and _fin(eps):
        if eps > 0:
            put("OSA_PE", price / eps)
        else:
            texts["OSA_PE"] = "n/a (loss)"
    if _fin(price) and _fin(equity) and _fin(shares) and shares > 0:
        if equity > 0:
            put("OSA_PB", price / (equity / shares))
        else:
            texts["OSA_PB"] = "n/a (negative equity)"
    if _fin(cap) and _fin(rev) and rev > 0:
        put("OSA_PS", cap / rev)
    if _fin(cap) and cap > 0 and _fin(fcf):
        put("OSA_FCF_Yield", fcf / cap)
    # EPS growth: a percentage from a positive base only (never from a loss)
    eps_growth, eps_change = NAN, ""
    if _fin(eps) and _fin(eps_year):
        if eps_year > 0:
            eps_growth = eps / eps_year - 1
            put("OSA_EPS_Growth", eps_growth)
            if eps < 0:
                eps_change = "turned to a loss"
        else:
            eps_change = ("turned profitable" if eps > 0 else "loss narrowing" if eps > eps_year * 0.95 else
                          "loss widening" if eps < eps_year * 1.10 else "loss steady")
    if eps_change:
        texts["OSA_EPS_Growth"] = eps_change
    if _fin(values.get("OSA_PE", NAN)) and _fin(eps_growth) and eps_growth > 0:
        put("OSA_PEG", values["OSA_PE"] / (eps_growth * 100))
    elif _fin(eps) and eps <= 0:
        texts["OSA_PEG"] = "n/a (loss)"
    # the cash runway
    burn = ocf if _fin(ocf) else fcf
    runway = max(cash_all, 0.0) / (-burn / 12) if _fin(burn) and burn < 0 and _fin(cash_all) else NAN
    put("OSA_Runway_Months", _round_to(runway, 1) if _fin(runway) else NAN)
    if _fin(burn) and burn >= 0:
        texts["OSA_Runway_Months"] = "not burning cash"
    # OSA's 52 week range
    if c.high_52w is not None and c.low_52w is not None and _fin(price) and c.high_52w > c.low_52w:
        put("OSA_52W_Position", (price - c.low_52w) / (c.high_52w - c.low_52w))
    if c.bar_days and c.bar_days < 200:
        texts["OSA_52W_Position"] = "since listing (%d sessions)" % c.bar_days
    # the analyst view (vendor estimates: they feed the score, their numbers are never shown)
    if c.target_mean_estimate is not None and _fin(price) and price > 0:
        put("OSA_Target_Upside_Hidden", c.target_mean_estimate / price - 1)
    if c.recommendation_estimate is not None:
        put("OSA_Recommendation_Hidden", c.recommendation_estimate)

    # ---- the ratios that cannot be computed, and why
    nofile = "" if filings else "no 10-Q / 10-K in the SEC XBRL company facts yet"

    def need(ratio, parts):
        if ratio in values or ratio in texts:
            return
        w = ", ".join(why for ok, why in parts if not ok)
        if nofile and "price" not in w:
            w = nofile + ("" if not w else " (" + w + ")")
        nc[ratio] = w if w else "inputs out of range"
    need("OSA_EPS_TTM", [(_fin(ni), "no net income of the last 12 months"),
                         (_fin(shares), "no count of US listed shares" if foreign else "no share count")])
    need("OSA_PE", [(_fin(price), "no price"), (_fin(eps), "no EPS")])
    need("OSA_PEG", [(_fin(eps_year), "no EPS a year earlier"), (not (_fin(eps_growth) and eps_growth <= 0), "EPS not growing")])
    need("OSA_PB", [(_fin(equity), "no equity"), (_fin(shares), "no share count")])
    need("OSA_PS", [(_fin(cap), "no market cap"), (_fin(rev), "no revenue")])
    need("OSA_Market_Cap", [(_fin(price), "no price"), (_fin(shares), "no share count")])
    need("OSA_Enterprise_Value", [(_fin(cap), "no market cap"), (_fin(debt), "no debt figure"), (_fin(cash_all), "no cash figure")])
    need("OSA_EV_EBITDA", [(_fin(ev), "no enterprise value"),
                           (_fin(ebitda), "no EBITDA (operating income + D&A of the same period)")])
    need("OSA_Free_Cash_Flow_TTM", [(_fin(ocf), "no operating cash flow"),
                                    (_fin(capex) and ocf_end == capex_end, "no capital spending for the same period")])
    need("OSA_FCF_Yield", [(_fin(fcf), "no free cash flow"), (_fin(cap), "no market cap")])
    need("OSA_FCF_Margin", [(_fin(fcf), "no free cash flow"), (_fin(rev), "no revenue")])
    need("OSA_ROE", [(_fin(ni), "no net income"), (_fin(equity), "no equity")])
    need("OSA_ROA", [(_fin(ni), "no net income"), (_fin(assets_v), "no total assets")])
    need("OSA_Gross_Margin", [(_fin(rev), "no revenue"), (_fin(gp) or _fin(cogs), "no gross profit or cost of revenue")])
    need("OSA_Operating_Margin", [(_fin(rev), "no revenue"), (_fin(op), "no operating income")])
    need("OSA_Net_Margin", [(_fin(rev), "no revenue"), (_fin(ni), "no net income")])
    need("OSA_Revenue_Growth", [(_fin(rev), "no revenue"), (_fin(rev_year), "no revenue a year earlier")])
    need("OSA_EPS_Growth", [(_fin(eps), "no EPS"), (_fin(eps_year), "no EPS a year earlier")])
    need("OSA_Debt_To_Equity", [(_fin(debt), "no debt figure"), (_fin(equity), "no equity")])
    need("OSA_Current_Ratio", [(_fin(cur_a), "no current assets"), (_fin(cur_l), "no current liabilities")])
    need("OSA_Cash_To_Debt", [(_fin(cash_all), "no cash figure"), (_fin(debt) and debt > 0, "no debt")])
    need("OSA_Runway_Months", [(_fin(burn), "no operating cash flow"), (_fin(cash_all), "no cash figure")])
    need("OSA_52W_Position", [(c.bar_days > 0, "no OSA daily bars")])

    # ---- the EPS context flag (losses only)
    e = {}
    flag = trend = reason = ""
    badges = []
    if _fin(eps) and eps > 0:
        e["points"] = 5
    elif not filings:
        flag = "new listing, limited history"
        reason = "no 10-Q / 10-K filed yet: trailing figures, cash flow and trends cannot be checked"
    elif _fin(eps) or _fin(ni):
        loss = eps < 0 if _fin(eps) else ni < 0
        if loss:
            oneoff = (impair if _fin(impair) else 0.0) + (restruct if _fin(restruct) else 0.0)
            rev_g = values.get("OSA_Revenue_Growth", NAN)
            if _fin(ocf) and ocf > 0 and _fin(fcf) and fcf > 0:
                flag = "loss, cash positive"
                reason = "operating cash flow " + big(ocf) + " and free cash flow " + big(fcf) + " are positive"
            elif (_fin(op) and op > 0 and _fin(ni) and ni < 0) or (_fin(ni) and ni < 0 and oneoff >= 0.5 * -ni):
                flag = "one-time charge"
                reason = ("operating income " + big(op) + " is positive; the loss is below the operating line"
                          if _fin(op) and op > 0 else
                          "impairment and restructuring " + big(oneoff) + " are at least half the loss")
            elif _fin(rev_g) and rev_g >= 0.20 and ((_fin(runway) and runway >= 24) or (_fin(burn) and burn >= 0)):
                flag = "growth stage, funded"
                reason = ("revenue +" + _p0(rev_g) + " a year, " +
                          (fixed(runway, 0) + " months of cash" if _fin(runway) else "no cash burn"))
            elif _fin(runway) and runway >= 24:
                flag = "loss, funded"
                reason = fixed(runway, 0) + " months of cash at the trailing burn"
            elif _fin(runway):
                flag = "loss, burning cash"
                reason = "only " + fixed(runway, 0) + " months of cash at the trailing burn"
            elif _fin(burn) and burn >= 0:
                flag = "loss, cash positive"
                reason = "operating cash flow is not negative"
            else:
                flag = "loss, cash flow unknown"
                reason = "no operating cash flow in the filings"
            # the trend: the trailing EPS against the trailing EPS one quarter and one year earlier
            last_two_profit = len(eps_quarters) >= 2 and eps_quarters[0].val > 0 and eps_quarters[1].val > 0
            rg = values.get("OSA_Revenue_Growth", NAN)
            if last_two_profit:
                trend = "turning profitable"
            elif _fin(eps) and _fin(eps_prev) and eps_prev < 0 and eps > eps_prev * 0.95:
                trend = "losses narrowing"
            elif _fin(eps) and _fin(eps_year) and eps_year < 0 and eps > eps_year * 0.95:
                trend = "losses narrowing"
            elif _fin(eps) and _fin(eps_prev) and eps < eps_prev * 1.10 and eps_prev < 0:
                trend = "deteriorating" if _fin(rg) and rg < 0 else "loss widening"
            elif not _fin(eps_prev) and not _fin(eps_year) and c.forward_eps_estimate is not None and _fin(eps):
                # no filed trend: the forward estimate may set the flag (its number is never shown)
                if c.forward_eps_estimate > 0:
                    trend = "turning profitable"
                elif c.forward_eps_estimate > eps:
                    trend = "losses narrowing"
            # badges: how much of the loss is below the operating line, how much is non-cash
            if _fin(ni) and ni < 0 and _fin(op) and op < 0 and ni < op:
                share = (op - ni) / -ni
                if share >= 0.25:
                    badges.append("~" + _p0(share) + " of loss non-operating")
            noncash = (sbc if _fin(sbc) else 0.0) + (da if _fin(da) else 0.0) + (impair if _fin(impair) else 0.0)
            if _fin(ni) and ni < 0 and noncash >= 0.5 * -ni:
                badges.append("non-cash costs ~" + _p0(min(noncash / -ni, 9.99)) + " of loss (stock comp, D&A, impairment)")
            if _fin(crypto) and crypto > 0:
                badges.append("digital asset treasury " + big(crypto))
        if flag:
            pts = FLAG_WEIGHTS.get(flag, 0) + _trend_step(trend)
            e["points"] = max(0, min(4, pts))
    if flag == "new listing, limited history" and _fin(eps):
        e["points"] = FLAG_WEIGHTS[flag]
    e["flag"] = flag
    e["trend"] = trend
    e["badges"] = badges
    e["why"] = reason
    label = flag
    if trend:
        label += ("" if not label else "; ") + trend
    e["label"] = label
    return {"values": values, "texts": texts, "inputs": inputs, "not_computable": nc, "eps": e, "filings": filings}


VENDOR_RATIO_FIELDS = ("Trailing_EPS", "Forward_EPS", "Trailing_PE", "Forward_PE", "PEG", "Price_To_Book", "Book_Value",
                       "Price_To_Sales", "EV_To_EBITDA", "ROE", "ROA", "Profit_Margin", "Operating_Margin", "Gross_Margin",
                       "Revenue_Growth", "Earnings_Growth", "Current_Ratio", "Quick_Ratio", "Debt_To_Equity",
                       "Free_Cash_Flow", "EBITDA", "Total_Cash", "Total_Debt", "Enterprise_Value", "Dividend_Yield",
                       "Payout_Ratio", "Target_Mean", "Target_High", "Target_Low", "Recommendation_Mean", "Target_Upside")


def vendor_ratio_fields():
    return list(VENDOR_RATIO_FIELDS)


def _check(cat, name, vendor, mx):
    return {"Category": cat, "Check": name, "Value": vendor, "OSA_Calc": "", "Points": None, "Max": mx,
            "Verdict": "no data"}


def _vtext(row, k, fmt):
    v = _num_field(row, k)
    return fmt(v) if _fin(v) else ""


def _c0(v):
    return commas(fixed(v, 0))


def osa_check_rows(calc, row):
    """The A219 checks (the parity check rows' categories and maxima; Value = the vendor's value of that check, for
    the internal page only; OSA_Calc = OSA's value, the column the open site shows)"""
    v, t, e, ncm = calc["values"], calc["texts"], calc["eps"], calc["not_computable"]
    out = []

    def val(k):
        return v[k] if k in v else NAN

    def txt(k):
        return t.get(k, "")

    def ncw(k):
        return ncm.get(k, "")

    def graded(r, x, shown, steps, else_words):
        r["OSA_Calc"] = shown
        for lo, lo_open, pts, words in steps:
            if (x > lo) if lo_open else (x >= lo):
                r["Points"], r["Verdict"] = pts, words
                return r
        r["Points"], r["Verdict"] = 0, else_words
        return r

    def na(r, why):
        r["OSA_Calc"] = why
        r["Verdict"] = why
        r["Applies"] = False
        return r

    def nodata(r, why):
        if why:
            r["Verdict"] = "no data (" + why + ")"
        return r

    # Profitability 25
    r = _check("Profitability", "EPS (ttm)", _vtext(row, "Trailing_EPS", _f2), 5)
    eps = val("OSA_EPS_TTM")
    label = e.get("label", "")
    if _fin(eps) and eps > 0:
        r["OSA_Calc"], r["Points"], r["Verdict"] = _f2(eps), 5, "profitable"
    elif _fin(eps) and "points" in e:
        r["OSA_Calc"], r["Points"] = _f2(eps), e["points"]
        r["Verdict"] = "loss: " + label + ("" if not e.get("why", "") else " (" + e["why"] + ")")
    else:
        r = nodata(r, ncw("OSA_EPS_TTM") if not label else label)
    out.append(r)

    r = _check("Profitability", "EPS trend", "", 5)
    g = val("OSA_EPS_Growth")
    ch, trend = txt("OSA_EPS_Growth"), e.get("trend", "")
    if _fin(eps) and eps > 0 and _fin(g):
        r["OSA_Calc"] = ("+" if g >= 0 else "") + _p1(g) + " a year"
        r["Points"] = 5 if g > 0 else 2
        r["Verdict"] = "earnings growing" if g > 0 else "profitable, not growing"
    elif _fin(eps) and eps > 0 and ch == "turned profitable":
        r["OSA_Calc"], r["Points"], r["Verdict"] = ch, 5, ch
    elif trend or ch:
        w = ch if not trend else trend
        p = (4 if w == "turning profitable" else 3 if w in ("losses narrowing", "loss narrowing") else
             1 if w == "loss steady" else 0)
        r["OSA_Calc"], r["Points"], r["Verdict"] = w, p, w
    elif _fin(eps) and eps < 0 and "points" in e:
        r["OSA_Calc"], r["Points"], r["Verdict"] = "steady", 1, "loss steady"
    else:
        r = nodata(r, ncw("OSA_EPS_Growth"))
    out.append(r)

    r = _check("Profitability", "Return on equity", _vtext(row, "ROE", _p1), 8)
    x = val("OSA_ROE")
    if _fin(x):
        r = graded(r, x, _p1(x), [(.15, False, 8, "excellent (15%+)"), (.08, False, 5, "good (8%+)"), (0, True, 2, "low")],
                   "negative")
    elif txt("OSA_ROE"):
        r = na(r, txt("OSA_ROE"))
    else:
        r = nodata(r, ncw("OSA_ROE"))
    out.append(r)

    r = _check("Profitability", "Net profit margin", _vtext(row, "Profit_Margin", _p1), 7)
    x = val("OSA_Net_Margin")
    if _fin(x):
        r = graded(r, x, _p1(x), [(.15, False, 7, "high (15%+)"), (.05, False, 4, "healthy (5%+)"), (0, True, 2, "thin")],
                   "negative")
    else:
        r = nodata(r, ncw("OSA_Net_Margin"))
    out.append(r)

    # Valuation 25
    r = _check("Valuation", "P/E (ttm)", _vtext(row, "Trailing_PE", _f2), 8)
    x = val("OSA_PE")
    if _fin(x):
        r = graded(r, -x, _f2(x), [(-15, False, 8, "cheap (15 or less)"), (-25, False, 5, "fair (25 or less)"),
                                   (-40, False, 2, "expensive (40 or less)")], "very expensive")
    elif txt("OSA_PE"):
        r = na(r, txt("OSA_PE"))
    else:
        r = nodata(r, ncw("OSA_PE"))
    out.append(r)

    r = _check("Valuation", "PEG ratio", _vtext(row, "PEG", _f2), 7)
    x = val("OSA_PEG")
    if _fin(x):
        r = graded(r, -x, _f2(x), [(-1, False, 7, "growth at a fair price (1 or less)"), (-2, False, 4, "fair (2 or less)"),
                                   (-3, False, 1, "rich")], "expensive for its growth")
    elif _fin(eps) and eps > 0 and _fin(g) and g <= 0:
        r["OSA_Calc"], r["Points"], r["Verdict"] = "no EPS growth", 0, "no earnings growth"
    elif txt("OSA_PEG"):
        r = na(r, txt("OSA_PEG"))
    else:
        r = nodata(r, ncw("OSA_PEG"))
    out.append(r)

    r = _check("Valuation", "Price / book", _vtext(row, "Price_To_Book", _f2), 5)
    x = val("OSA_PB")
    if _fin(x):
        r = graded(r, -x, _f2(x), [(-3, False, 5, "reasonable (3 or less)"), (-6, False, 2, "high")], "very high")
    elif txt("OSA_PB"):
        r = na(r, txt("OSA_PB"))
    else:
        r = nodata(r, ncw("OSA_PB"))
    out.append(r)

    r = _check("Valuation", "EV / EBITDA", _vtext(row, "EV_To_EBITDA", _f2), 5)
    x = val("OSA_EV_EBITDA")
    if _fin(x):
        r = graded(r, -x, _f2(x), [(-10, False, 5, "cheap (10 or less)"), (-20, False, 2, "fair (20 or less)")], "expensive")
    elif txt("OSA_EV_EBITDA"):
        r["OSA_Calc"], r["Points"], r["Verdict"] = txt("OSA_EV_EBITDA"), 0, "negative EBITDA"
    else:
        r = nodata(r, ncw("OSA_EV_EBITDA"))
    out.append(r)

    # Financial health 25
    r = _check("Financial health", "Debt / equity", _vtext(row, "Debt_To_Equity", _f2), 10)
    x = val("OSA_Debt_To_Equity")
    if _fin(x):
        r = graded(r, -x, _f2(x) + (" (no debt reported)" if txt("OSA_Debt") == "none reported" else ""),
                   [(-0.5, True, 10, "low debt"), (-1, True, 7, "moderate debt"), (-2, True, 3, "high debt")],
                   "very high debt")
    elif txt("OSA_Debt_To_Equity"):
        r = na(r, txt("OSA_Debt_To_Equity"))
    else:
        r = nodata(r, ncw("OSA_Debt_To_Equity"))
    out.append(r)

    r = _check("Financial health", "Current ratio", _vtext(row, "Current_Ratio", _f2), 7)
    x = val("OSA_Current_Ratio")
    if _fin(x):
        r = graded(r, x, _f2(x), [(1.5, False, 7, "strong (1.5+)"), (1, False, 4, "adequate (1+)")],
                   "short term bills exceed short term assets")
    else:
        r = nodata(r, ncw("OSA_Current_Ratio"))
    out.append(r)

    r = _check("Financial health", "Free cash flow", _vtext(row, "Free_Cash_Flow", _c0), 8)
    x, runway, crypto = val("OSA_Free_Cash_Flow_TTM"), val("OSA_Runway_Months"), val("OSA_Digital_Assets")
    dat = "; digital asset treasury " + big(crypto) + " (not counted as cash)" if _fin(crypto) and crypto > 0 else ""
    if _fin(x):
        r["OSA_Calc"] = big(x)
        if x > 0:
            r["Points"], r["Verdict"] = 8, "positive"
        elif _fin(runway):
            r["Points"] = 3 if runway >= 24 else 1 if runway >= 12 else 0
            r["Verdict"] = (("burning cash, funded" if runway >= 24 else "burning cash") + " (" + fixed(runway, 0) +
                            " months of cash)" + dat)
        else:
            r["Points"], r["Verdict"] = 0, "burning cash" + dat
    elif txt("OSA_Free_Cash_Flow_TTM"):
        r = na(r, txt("OSA_Free_Cash_Flow_TTM"))
    else:
        r = nodata(r, ncw("OSA_Free_Cash_Flow_TTM"))
    out.append(r)

    # Growth 15
    r = _check("Growth", "Revenue growth", _vtext(row, "Revenue_Growth", _p1), 8)
    x = val("OSA_Revenue_Growth")
    if _fin(x):
        r = graded(r, x, _p1(x), [(.15, False, 8, "fast (15%+)"), (.05, False, 5, "steady (5%+)"), (0, True, 2, "slow")],
                   "shrinking")
    else:
        r = nodata(r, ncw("OSA_Revenue_Growth"))
    out.append(r)

    r = _check("Growth", "Earnings growth", _vtext(row, "Earnings_Growth", _p1), 7)
    x = val("OSA_EPS_Growth")
    ch = txt("OSA_EPS_Growth")
    if _fin(x) and not ch:
        r = graded(r, x, _p1(x), [(.15, False, 7, "fast (15%+)"), (0, True, 3, "growing")], "shrinking")
    elif ch:   # from a loss (or into one): words, never a percentage
        r["OSA_Calc"] = ch
        r["Points"] = 7 if ch == "turned profitable" else 3 if ch == "loss narrowing" else 1 if ch == "loss steady" else 0
        r["Verdict"] = ch
    else:
        r = nodata(r, ncw("OSA_EPS_Growth"))
    out.append(r)

    # Analyst view 10: the vendor's estimates, scored on OSA's price, never shown
    r = _check("Analyst view", "Upside to mean target", _vtext(row, "Target_Upside", _p1), 6)
    x = val("OSA_Target_Upside_Hidden")
    if _fin(x):
        r = graded(r, x, "hidden (analyst estimate)", [(.20, False, 6, "large (20%+)"), (.05, False, 3, "some (5%+)"),
                                                       (0, True, 1, "small")], "price is above the target")
    out.append(r)

    r = _check("Analyst view", "Recommendation (1 buy - 5 sell)", _vtext(row, "Recommendation_Mean", lambda z: fixed(z, 1)), 4)
    x = val("OSA_Recommendation_Hidden")
    if _fin(x):
        r = graded(r, -x, "hidden (analyst estimate)", [(-2, False, 4, "buy"), (-3, False, 2, "hold")], "sell")
    out.append(r)
    return out


def osa_score(calc, row, min_coverage):
    """(score fields, check rows): n/a checks count as covered and earn nothing and lose nothing; FAM_Confidence "low"
    under 70% coverage"""
    rows = osa_check_rows(calc, row)
    available = earned = total = na = 0
    for r in rows:
        total += r["Max"]
        if "Applies" in r and not r["Applies"]:
            na += r["Max"]
        elif r["Points"] is not None:
            available += r["Max"]
            earned += r["Points"]
    score = _round_to(100.0 * earned / available, 1) if available else NAN
    coverage = float(available + na) / float(total)
    out = {"FAM_Score": score}
    rating = "Limited data"
    if available and coverage >= min_coverage:
        rating = "Strong" if score >= 70 else "Fair" if score >= 50 else "Weak" if score >= 30 else "Poor"
    out["FAM_Rating"] = rating
    out["FAM_Points"] = earned
    out["FAM_Points_Available"] = available
    out["Coverage"] = _round_to(coverage, 2)
    for cat in ("Profitability", "Valuation", "Financial health", "Growth", "Analyst view"):
        cmax = pts = 0
        for r in rows:
            if r["Points"] is not None and r["Category"] == cat:
                cmax += r["Max"]
                pts += r["Points"]
        out["Score_" + cat.replace(" ", "_")] = _round_to(100.0 * pts / cmax, 0) if cmax else NAN
    out["FAM_Confidence"] = "low" if coverage < 0.7 else "normal"
    return out, rows


def _hit(s):
    return s.get("Hit") is True


def osa_toxic(signals_in, calc, row):
    """(fields, signals): the toxic signals re-graded (A219): Altman Z'' and negative equity count as severe only with
    leverage, weak liquidity or a short runway; otherwise the signal is a "Watch" and the status, with no other hit,
    is "Watch\""""
    v = calc["values"]

    def val(k):
        return v[k] if k in v else NAN
    de, debt, cap, runway = val("OSA_Debt_To_Equity"), val("OSA_Debt"), val("OSA_Market_Cap"), val("OSA_Runway_Months")
    current, equity, ebitda, fcf = val("OSA_Current_Ratio"), val("OSA_Equity"), val("OSA_EBITDA_TTM"), val("OSA_Free_Cash_Flow_TTM")
    crypto = val("OSA_Digital_Assets")
    if not _fin(cap):
        cap = _num_field(row, "Market_Cap")   # a raw count of the profile
    not_burning = calc["texts"].get("OSA_Runway_Months", "") == "not burning cash"
    leverage = (_fin(de) and de >= 0.1) or (_fin(debt) and _fin(cap) and cap > 0 and debt > cap)
    weak_liq = _fin(current) and current < 1
    short_runway = _fin(runway) and runway < 24

    def facts():
        s = ""
        if _fin(de):
            s += "D/E " + _f2(de)
        elif _fin(debt) and debt == 0:
            s += "no debt reported"
        if _fin(current):
            s += ("" if not s else ", ") + "current ratio " + _f2(current)
        if _fin(runway):
            s += ("" if not s else ", ") + fixed(runway, 0) + " months of cash"
        elif not_burning:
            s += ("" if not s else ", ") + "not burning cash"
        return s if s else "no filed balance sheet to check leverage, liquidity or runway"
    signals, watch = [], []
    for s0 in signals_in:
        s = dict(s0)
        name = s.get("Signal", "")
        hit = _hit(s)
        if name == "Negative shareholders' equity" and _fin(equity):
            hit = equity < 0
            s["Hit"] = hit
            s["Value"] = "liabilities exceed assets" if hit else "positive"
        if name == "Cash runway under 12 months" and (_fin(runway) or not_burning):
            hit = _fin(runway) and runway < 12
            s["Hit"] = hit
            s["Value"] = fixed(runway, 1) + " months" if _fin(runway) else "not burning cash"
            if _fin(crypto) and crypto > 0:
                s["Value"] = s["Value"] + "; digital asset treasury " + big(crypto) + " not counted"
        if name == "Altman Z'' under 1.1" and hit and not (leverage or short_runway):
            s["Hit"] = False
            s["Watch"] = True
            watch.append("Altman Z'' " + s.get("Value", "") + " without leverage or a short runway (" + facts() + ")")
        elif name == "Negative shareholders' equity" and hit and not (weak_liq or short_runway):
            s["Hit"] = False
            s["Watch"] = True
            watch.append("negative equity without weak liquidity or a short runway (" + facts() + ")")
        if s.get("Group", "") == "Warning sign":
            if name == "Current ratio under 1" and _fin(current):
                s["Hit"] = current < 1
                s["Value"] = _f2(current)
            elif name == "Negative EBITDA and free cash flow" and _fin(ebitda) and _fin(fcf):
                s["Hit"] = ebitda < 0 and fcf < 0
                s["Value"] = "EBITDA " + big(ebitda) + ", FCF " + big(fcf)
            elif name == "Debt above the market cap" and _fin(debt) and _fin(cap):
                s["Hit"] = cap > 0 and debt > cap
                s["Value"] = big(debt) + " vs " + big(cap)
            elif name == "Market cap under $25M" and _fin(cap):
                s["Hit"] = 0 < cap < 25e6
                s["Value"] = big(cap)
        signals.append(s)
    hits = {}
    for sg in signals:
        if _hit(sg):
            hits[sg["Group"]] = hits.get(sg["Group"], 0) + 1
    severe = hits.get("Severe distress", 0) + hits.get("Delisting", 0)
    rs, warn = hits.get("Reverse split", 0), hits.get("Warning sign", 0)
    status = ""
    if (rs and severe) or severe >= 2:
        status = "Toxic"
    elif rs or severe or warn >= 2:
        status = "At risk"
    elif watch:
        status = "Watch"
    reasons = ""
    for sg in signals:
        if not _hit(sg) or sg["Group"] == "Warning sign":
            continue
        vv = sg["Value"]
        reasons += ("" if not reasons else "; ") + sg["Signal"] + ("" if not vv else " (" + vv + ")")
    if status and warn:
        warns = ", ".join(sg["Signal"] for sg in signals if _hit(sg) and sg["Group"] == "Warning sign")
        reasons = "warning signs: " + warns if not reasons else reasons + "; warning signs: " + warns
    if status and watch:
        w = "; ".join(watch)
        reasons = "watch: " + w if not reasons else reasons + "; watch: " + w
    fields = {"Toxic_Status": status, "Toxic_Reasons": "" if not status else reasons}
    if _fin(runway):
        fields["Cash_Runway_Months"] = runway
    return fields, signals


def apply_osa(answer, c, min_coverage, drives):
    """The cache entry of a company rewritten on OSA's values (row, checks, signals and "osa_calc")"""
    calc = osa_calc(c)
    row = answer["row"]
    sc_fields, sc_rows = osa_score(calc, row, min_coverage)
    tx_fields, tx_signals = osa_toxic(answer["signals"], calc, row)
    calc["score"] = sc_fields
    calc["drives"] = drives
    if drives:
        for k, x in sc_fields.items():
            row[k] = x
    else:
        # A411: the plans follow the profile's score; OSA's ratios stand beside it
        coverage, score = _num_field(row, "Coverage"), _num_field(row, "FAM_Score")
        row["FAM_Confidence"] = "low" if not _fin(coverage) or coverage < 0.7 else "normal"
        if row.get("FAM_Rating") == "Toxic":   # the toxic grade is given again below
            row["FAM_Rating"] = ("Limited data" if not _fin(score) or not _fin(coverage) or coverage < min_coverage else
                                 "Strong" if score >= 70 else "Fair" if score >= 50 else "Weak" if score >= 30 else "Poor")
        checks = [dict(x) for x in answer["checks"]]
        for ck in checks:
            ck["OSA_Calc"] = ""
            for o in sc_rows:
                if o["Check"] == ck["Check"]:
                    ck["OSA_Calc"] = o["OSA_Calc"]
        sc_rows = checks
    for k, x in tx_fields.items():
        row[k] = x
    if row["Toxic_Status"] == "Toxic":
        row["FAM_Rating"] = "Toxic"
    row["EPS_Flag"] = calc["eps"]["label"]
    row["EPS_Flag_Notes"] = "; ".join(calc["eps"]["badges"])
    for k, x in calc["values"].items():
        if "_Hidden" not in k:
            row[k] = x
    answer["checks"] = sc_rows
    answer["signals"] = tx_signals
    answer["osa_calc"] = calc
