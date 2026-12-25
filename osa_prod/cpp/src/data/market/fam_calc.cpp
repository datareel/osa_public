// SPDX-License-Identifier: GPL-3.0-or-later
// fam_calc.cpp: OSA's own company ratios, the EPS context flag and the A219 FAM score (fam_calc.h).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#include "fam_calc.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <set>

namespace osa::market::famfund {

namespace {
const double NaN = std::nan("");
bool fin(double x) { return std::isfinite(x); }
double of(const std::optional<double> &v) { return v ? *v : NaN; }
std::string fixed(double v, int dec) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", dec, v);
  return b;
}
std::string commas(const std::string &f) {
  size_t start = f[0] == '-' || f[0] == '+' ? 1 : 0, dot = f.find('.');
  if(dot == std::string::npos) dot = f.size();
  std::string ip = f.substr(start, dot - start), o;
  int k = 0;
  for(int i = static_cast<int>(ip.size()) - 1; i >= 0; i--) {
    o.insert(o.begin(), ip[static_cast<size_t>(i)]);
    if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ',');
  }
  return f.substr(0, start) + o + f.substr(dot);
}
std::string f2(double v) { return fixed(v, 2); }
std::string p1(double v) { return fixed(v * 100.0, 1) + "%"; }
std::string p0(double v) { return fixed(v * 100.0, 0) + "%"; }
// 1.23T, 4.56B, 7.89M (sign kept)
std::string big(double v) {
  static const std::pair<double, const char *> L[] = {{1e12, "T"}, {1e9, "B"}, {1e6, "M"}, {1e3, "K"}};
  for(const auto &l : L)
    if(std::fabs(v) >= l.first) return commas(fixed(v / l.first, 2)) + l.second;
  return commas(fixed(v, 0));
}
double round_to(double x, int d) {
  if(!fin(x)) return x;
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", d, x);
  return std::strtod(b, nullptr);
}
double num_field(const J &o, const char *k) {
  if(!o.is_object() || !o.contains(k)) return NaN;
  auto v = number(o[k]);
  return v ? *v : NaN;
}
long long dnum(const std::string &s) { return xbrl::day_num(s); }

// ---- the tags (us-gaap first, then IFRS) ----
const std::vector<std::string> NI = {"NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent",
                                     "ProfitLoss"};
const std::vector<std::string> REV = {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                                      "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"};
const std::vector<std::string> GP = {"GrossProfit"};
const std::vector<std::string> COGS = {"CostOfRevenue", "CostOfGoodsAndServicesSold"};
const std::vector<std::string> OPINC = {"OperatingIncomeLoss", "ProfitLossFromOperatingActivities"};
const std::vector<std::string> OCF = {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                                      "CashFlowsFromUsedInOperatingActivities"};
const std::vector<std::string> CAPEX = {"PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                                        "PaymentsToAcquireProductiveAssets"};
const std::vector<std::string> DA = {"DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet",
                                     "DepreciationAndAmortisationExpense", "Depreciation"};
const std::vector<std::string> SBC = {"ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"};
const std::vector<std::string> IMPAIR = {"AssetImpairmentCharges", "GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss",
                                         "ImpairmentOfIntangibleAssetsExcludingGoodwill", "ImpairmentOfLongLivedAssetsHeldForUse"};
const std::vector<std::string> RESTRUCT = {"RestructuringCharges"};
const std::vector<std::string> EPS = {"EarningsPerShareDiluted", "EarningsPerShareBasic", "BasicAndDilutedEarningsLossPerShare"};
const std::vector<std::string> EQUITY = {"StockholdersEquity", "EquityAttributableToOwnersOfParent",
                                         "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"};
const std::vector<std::string> CASH = {"CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"};
const std::vector<std::string> STINV = {"ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                                        "OtherShortTermInvestments"};
const std::vector<std::string> DEBT_ANY = {"LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings",
                                           "ConvertibleNotesPayable", "ConvertibleNotesPayableCurrent", "ConvertibleDebtNoncurrent",
                                           "LongTermDebtAndCapitalLeaseObligations", "SeniorNotes", "NotesPayable", "LineOfCredit",
                                           "Borrowings", "NoncurrentBorrowings", "CurrentBorrowings"};
const std::vector<std::string> CRYPTO = {"CryptoAssetFairValue", "CryptoAssetFairValueNoncurrent"};

// the quarters of one tag
std::vector<Quarter> quarters_of_tag(const J &facts, const std::string &tag, const std::string &unit) {
  std::map<std::pair<std::string, std::string>, xbrl::Fact> by;   // (start, end) -> the newest filing
  for(auto &f : xbrl::duration_facts(facts, tag, unit)) {
    auto k = std::make_pair(f.start, f.end);
    auto it = by.find(k);
    if(it == by.end() || f.filed >= it->second.filed) by[k] = f;
  }
  std::map<std::string, std::pair<double, std::string>> q;   // end -> (value, filed): 3 month facts first
  for(auto &kv : by) {
    const auto &f = kv.second;
    long long len = dnum(f.end) - dnum(f.start);
    if(len >= 80 && len <= 100) {
      auto it = q.find(f.end);
      if(it == q.end() || f.filed > it->second.second) q[f.end] = {f.val, f.filed};
    }
  }
  // a year-to-date fact less the one a quarter shorter (same start): the quarter in between
  for(auto &kb : by) {
    const auto &b = kb.second;
    long long lb = dnum(b.end) - dnum(b.start);
    if(lb <= 100 || lb > 380 || q.count(b.end)) continue;
    for(auto &ka : by) {
      const auto &a = ka.second;
      long long la = dnum(a.end) - dnum(a.start), gap = dnum(b.end) - dnum(a.end);
      if(la < 80 || std::llabs(dnum(a.start) - dnum(b.start)) > 10 || gap < 80 || gap > 100) continue;
      q[b.end] = {b.val - a.val, b.filed};
      break;
    }
  }
  std::vector<Quarter> out;
  for(auto &kv : q) out.push_back({kv.first, kv.second.first});
  return out;
}
// the newest chain of consecutive quarters (newest first)
std::vector<Quarter> chain_of(const std::vector<Quarter> &qs) {
  std::vector<Quarter> c;
  if(qs.empty()) return c;
  c.push_back(qs.back());
  for(int i = static_cast<int>(qs.size()) - 2; i >= 0; i--) {
    long long gap = dnum(c.back().end) - dnum(qs[static_cast<size_t>(i)].end);
    if(gap < 80) continue;
    if(gap > 100) break;
    c.push_back(qs[static_cast<size_t>(i)]);
  }
  return c;
}
// the newest annual values (350-380 days), newest first
std::vector<Quarter> annuals_of(const J &facts, const std::vector<std::string> &tags, const std::string &unit) {
  for(auto &tag : tags) {
    std::map<std::string, std::pair<double, std::string>> a;
    for(auto &f : xbrl::duration_facts(facts, tag, unit)) {
      long long len = dnum(f.end) - dnum(f.start);
      if(len < 350 || len > 380) continue;
      auto it = a.find(f.end);
      if(it == a.end() || f.filed >= it->second.second) a[f.end] = {f.val, f.filed};
    }
    if(a.empty()) continue;
    std::vector<Quarter> out;
    for(auto it = a.rbegin(); it != a.rend(); ++it) out.push_back({it->first, it->second.first});
    return out;
  }
  return {};
}
}  // namespace

std::vector<Quarter> quarters_of(const J &facts, const std::vector<std::string> &tags, const std::string &unit) {
  std::vector<Quarter> best;
  for(auto &t : tags) {
    auto q = quarters_of_tag(facts, t, unit);
    if(!q.empty() && (best.empty() || q.back().end > best.back().end)) best = q;
  }
  return best;
}

namespace {
const std::vector<std::string> SHARE_COUNTS = {"WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"};
// today's shares for one share when `filed` was written: every split since (a filing after a split restates its figures)
double split_since(const std::vector<std::pair<std::string, double>> &splits, const std::string &filed) {
  double k = 1;
  for(auto &s : splits)
    if(s.second > 0 && s.first > filed) k *= s.second;
  return k;
}
// A411: the per share and share count facts alone, each on today's shares: EPS over the splits since its filing,
// counts times them (as filed, 4 quarters filed on both sides of a split add up to no EPS at all)
J on_todays_shares(const J &facts, const std::vector<std::pair<std::string, double>> &splits) {
  J out = J::object();
  out["facts"] = J::object();
  if(!facts.is_object() || !facts.contains("facts") || !facts["facts"].is_object()) return out;
  for(const char *tax : {"us-gaap", "ifrs-full"}) {
    if(!facts["facts"].contains(tax)) continue;
    const J &src = facts["facts"][tax];
    for(const auto *tags : {&EPS, &SHARE_COUNTS})
      for(auto &tag : *tags) {
        if(!src.contains(tag)) continue;
        J node = src[tag];
        if(node.contains("units") && node["units"].is_object())
          for(auto u = node["units"].begin(); u != node["units"].end(); ++u) {
            if(!u.value().is_array()) continue;
            for(auto &r : u.value()) {
              if(!r.is_object() || !r.contains("val") || !r["val"].is_number()) continue;
              double k = split_since(splits, r.value("filed", ""));
              if(k != 1) r["val"] = tags == &EPS ? r["val"].get<double>() / k : r["val"].get<double>() * k;
            }
          }
        out["facts"][tax][tag] = node;
      }
  }
  return out;
}
// A411: the newest report of the company is a foreign filer's (20-F / 40-F): its share counts and per share figures
// are ordinary shares, and the US price is of a depositary share, which may be any number of them
bool foreign_filer(const J &facts) {
  if(!facts.is_object() || !facts.contains("facts") || !facts["facts"].is_object()) return false;
  std::string filed, form;
  for(auto tax = facts["facts"].begin(); tax != facts["facts"].end(); ++tax)
    for(const char *tag : {"EntityCommonStockSharesOutstanding", "Assets", "StockholdersEquity", "EquityAttributableToOwnersOfParent",
                           "Equity", "NetIncomeLoss", "ProfitLoss"}) {
      if(!tax.value().is_object() || !tax.value().contains(tag) || !tax.value()[tag].contains("units")) continue;
      for(auto &u : tax.value()[tag]["units"])
        for(auto &r : u) {
          std::string f = r.value("form", ""), d = r.value("filed", "");
          if(xbrl::report_form(f) && d > filed) {
            filed = d;
            form = f;
          }
        }
    }
  return form.rfind("20-F", 0) == 0 || form.rfind("40-F", 0) == 0;
}
}  // namespace

double ttm_back(const J &facts, const std::vector<std::string> &tags, int back, std::string *end, const std::string &unit) {
  auto c = chain_of(quarters_of(facts, tags, unit));
  auto ann = annuals_of(facts, tags, unit);
  // quarters when they reach at least as far as the newest annual report
  if(static_cast<int>(c.size()) >= back + 4 && (ann.empty() || c[0].end >= ann[0].end)) {
    double s = 0;
    for(int i = back; i < back + 4; i++) s += c[static_cast<size_t>(i)].val;
    if(end) *end = c[static_cast<size_t>(back)].end;
    return s;
  }
  if(!ann.empty() && (c.size() < 4 || ann[0].end > c[0].end)) {
    size_t k = back == 0 ? 0 : back == 4 ? 1 : 99;
    if(k < ann.size()) {
      if(end) *end = ann[k].end;
      return ann[k].val;
    }
  }
  return NaN;
}

CalcInputs calc_inputs(const J *facts, Day today, const J &bars_1d, const J &info, const J &row) {
  CalcInputs in;
  in.facts = facts && facts->is_object() ? facts : nullptr;
  in.today = today;
  if(bars_1d.is_array() && !bars_1d.empty()) {
    // [[date, o, h, l, c, v], ...]: the newest close; high and low of up to 252 sessions
    size_t n = bars_1d.size(), from = n > 252 ? n - 252 : 0;
    double hi = NaN, lo = NaN, close = NaN;
    int days = 0;
    for(size_t i = from; i < n; i++) {
      const J &b = bars_1d[i];
      if(!b.is_array() || b.size() < 5) continue;
      auto h = number(b[2]), l = number(b[3]), c = number(b[4]);
      if(!h || !l || !c) continue;
      hi = fin(hi) ? std::max(hi, *h) : *h;
      lo = fin(lo) ? std::min(lo, *l) : *l;
      close = *c;
      days++;
    }
    if(fin(close)) {
      in.price = close;
      in.price_from = "OSA daily bars";
      in.high_52w = hi;
      in.low_52w = lo;
      in.bar_days = days;
    }
  }
  if(!in.price) {
    double p = num_field(info, "currentPrice");
    if(!fin(p)) p = num_field(row, "Price");
    if(fin(p)) {
      in.price = p;
      in.price_from = "company profile";
    }
  }
  auto opt = [](double v) { return fin(v) ? std::optional<double>(v) : std::nullopt; };
  if(row.is_object() && row.contains("Industry") && row["Industry"].is_string()) in.industry = row["Industry"].get<std::string>();
  in.profile_shares = opt(num_field(info, "sharesOutstanding"));
  in.profile_revenue = opt(num_field(info, "totalRevenue"));
  if(!in.profile_revenue) in.profile_revenue = opt(num_field(row, "Total_Revenue"));
  in.profile_net_income = opt(num_field(info, "netIncomeToCommon"));
  in.target_mean_estimate = opt(num_field(row, "Target_Mean"));
  in.recommendation_estimate = opt(num_field(row, "Recommendation_Mean"));
  in.forward_eps_estimate = opt(num_field(row, "Forward_EPS"));
  return in;
}

namespace {
// The EPS context flag weights (points of the 5 point "EPS (ttm)" check; docs/market_data.md "The EPS flag")
struct FlagWeight {
  const char *flag;
  int points;
};
const FlagWeight FLAG_WEIGHTS[] = {
    {"loss, cash positive", 4},          // operating and free cash flow positive: the loss is accounting, not cash
    {"one-time charge", 3},              // operating profit, or impairment / restructuring at least half the loss
    {"growth stage, funded", 3},         // revenue up 20%+ a year and 24+ months of cash (or no cash burn)
    {"loss, funded", 2},                 // burning cash with 24+ months of cash
    {"new listing, limited history", 1}, // no 10-Q / 10-K yet: the profile's counts only
    {"loss, cash flow unknown", 1},      // no operating cash flow filed
    {"loss, burning cash", 0},           // burning cash with under 24 months of cash
};
int flag_points(const std::string &flag) {
  for(auto &w : FLAG_WEIGHTS)
    if(flag == w.flag) return w.points;
  return 0;
}
// the trend's step on those points (capped at 4: a loss never earns the profitable 5)
int trend_step(const std::string &trend) {
  if(trend == "turning profitable") return 2;
  if(trend == "losses narrowing") return 1;
  if(trend == "loss widening" || trend == "deteriorating") return -1;
  return 0;
}
}  // namespace

J osa_calc(const CalcInputs &in) {
  J values = J::object(), texts = J::object(), inputs = J::array(), nc = J::object();
  auto put = [&](const char *k, double v) {
    if(fin(v)) values[k] = v;
  };
  const std::string stale = iso_day(in.today - 457);     // the balance sheet: a foreign filer has one a year
  // A411: "trailing 12 months" ends with the newest quarter, 200 days old at most (a quarter and its filing time); an
  // older annual value is last year's result, not the trailing one
  const std::string stale_ttm = iso_day(in.today - 200);
  static const J none = J::object();
  const J &f = in.facts ? *in.facts : none;
  const J shares_f = on_todays_shares(f, in.splits);
  const bool foreign = foreign_filer(f);
  const bool bank = in.industry.find("Bank") != std::string::npos;
  auto ttm = [&](const std::vector<std::string> &tags, int back = 0, std::string *end = nullptr, const std::string &unit = "USD") {
    std::string e;
    double v = ttm_back(unit == "USD" ? f : shares_f, tags, back, &e, unit);
    if(back == 0 && (e.empty() || e < stale_ttm)) return NaN;
    if(end) *end = e;
    return v;
  };

  // ---- the filings
  std::string ni_end, rev_end, ocf_end, capex_end, op_end, da_end;
  double ni = ttm(NI, 0, &ni_end), rev = ttm(REV, 0, &rev_end), ocf = ttm(OCF, 0, &ocf_end), capex = ttm(CAPEX, 0, &capex_end);
  double op = ttm(OPINC, 0, &op_end), da = ttm(DA, 0, &da_end), sbc = ttm(SBC), restruct = ttm(RESTRUCT);
  double gp = ttm(GP), cogs = ttm(COGS);
  double impair = NaN;
  for(auto &t : IMPAIR) {
    double v = ttm({t});
    if(fin(v) && (!fin(impair) || v > impair)) impair = v;
  }
  bool filings = fin(ni) || fin(rev) || fin(ocf);
  std::string eps_end;
  double eps_q = foreign ? NaN : ttm(EPS, 0, &eps_end, "USD/shares");
  // a year of growth needs both years from the same filings: no filed EPS, no growth (never a profile's figure over a
  // filed one)
  double eps_prev = fin(eps_q) ? ttm_back(shares_f, EPS, 1, nullptr, "USD/shares") : NaN;
  double eps_year = fin(eps_q) ? ttm_back(shares_f, EPS, 4, nullptr, "USD/shares") : NaN;
  double rev_year = fin(rev) ? ttm_back(f, REV, 4, nullptr, "USD") : NaN;
  auto eps_quarters = fin(eps_q) ? chain_of(quarters_of(shares_f, EPS, "USD/shares")) : std::vector<Quarter>();
  // the balance sheet: the newest one, under 457 days old
  xbrl::Ttm assets = xbrl::latest_instant(f, {"Assets"}, stale);
  std::string bs = assets.end;
  auto at = [&](const std::vector<std::string> &tags) { return bs.empty() ? NaN : xbrl::instant_at(f, tags, bs); };
  double equity = at(EQUITY), cur_a = at({"AssetsCurrent"}), cur_l = at({"LiabilitiesCurrent"}), cash = at(CASH), stinv = at(STINV);
  double crypto = at(CRYPTO);
  double debt = NaN;
  bool debt_none = false;
  if(in.facts) {
    J p = edgar_profile(f, in.today);
    if(p.contains("totalDebt") && p["totalDebt"].is_number()) debt = p["totalDebt"].get<double>();
    if(!fin(debt) && !bs.empty()) {
      bool any = false;
      for(auto &t : DEBT_ANY) {
        auto v = xbrl::tag_values(f, t, false, true);
        if(!v.empty() && v.rbegin()->first >= stale) any = true;
      }
      if(!any) {
        debt = 0;
        debt_none = true;
      }
    }
  }
  // shares: the cover page count (every class of the newest filing), else the newest diluted weighted count, else
  // the profile's count
  double shares = NaN;
  std::string shares_from;
  if(!foreign && f.is_object() && f.contains("facts") && f["facts"].contains("dei") && f["facts"]["dei"].contains("EntityCommonStockSharesOutstanding")) {
    const J &u = f["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"];
    if(u.is_object() && u.contains("shares")) {
      std::string best_filed, best_accn;
      for(auto &r : u["shares"])
        if(r.contains("filed") && r["filed"].is_string() && r["filed"].get<std::string>() > best_filed) {
          best_filed = r["filed"].get<std::string>();
          best_accn = r.value("accn", "");
        }
      if(!best_filed.empty() && best_filed >= stale) {
        double s = 0;
        for(auto &r : u["shares"])
          if(r.value("accn", "") == best_accn && r.contains("val") && r["val"].is_number()) s += r["val"].get<double>();
        if(s > 0) {
          shares = s * split_since(in.splits, best_filed);
          shares_from = "SEC filing cover (shares outstanding)";
        }
      }
    }
  }
  if(!foreign && !fin(shares)) {
    // a weighted count is an average, not a quarter's flow: the 3 month value itself (a derived difference is not)
    std::string e;
    for(auto &t : SHARE_COUNTS)
      for(auto &x : xbrl::duration_facts(shares_f, t, "shares")) {
        long long len = dnum(x.end) - dnum(x.start);
        if(len >= 80 && len <= 100 && x.end >= stale && x.end > e) {
          e = x.end;
          shares = x.val;
        }
      }
    if(fin(shares)) shares_from = "SEC filing (weighted shares, newest quarter)";
  }
  if(!fin(shares) && in.profile_shares) {
    shares = *in.profile_shares;
    shares_from = "company profile (shares outstanding)";
  }
  if(!fin(ni) && in.profile_net_income) {
    ni = *in.profile_net_income;
    inputs.push_back("net income: company profile (trailing 12 months)");
  }
  if(!fin(rev) && in.profile_revenue) {
    rev = *in.profile_revenue;
    inputs.push_back("revenue: company profile (trailing 12 months)");
  }
  if(filings) inputs.push_back("SEC XBRL company facts: trailing 12 months to " + (ni_end.empty() ? rev_end : ni_end) + (bs.empty() ? "" : ", balance sheet " + bs));
  if(!shares_from.empty()) inputs.push_back("shares: " + shares_from);
  if(in.price) inputs.push_back("price: " + in.price_from);
  if(in.bar_days) inputs.push_back("52 week range: OSA daily bars (" + std::to_string(in.bar_days) + " sessions)");

  // ---- the values
  double price = of(in.price);
  double eps = fin(eps_q) ? eps_q : (fin(ni) && fin(shares) && shares > 0 ? ni / shares : NaN);
  put("OSA_EPS_TTM", fin(eps) ? round_to(eps, 4) : NaN);
  put("OSA_Net_Income_TTM", ni);
  put("OSA_Revenue_TTM", rev);
  put("OSA_Operating_Income_TTM", op);
  put("OSA_Operating_Cash_Flow_TTM", ocf);
  if(bank) {   // deposits and loans run through a bank's operating cash flow: it says nothing about burning cash
    ocf = NaN;
    for(const char *k : {"OSA_Free_Cash_Flow_TTM", "OSA_FCF_Margin", "OSA_FCF_Yield", "OSA_Runway_Months", "OSA_Debt_To_Equity"}) texts[k] = "n/a (a bank)";
  }
  double fcf = fin(ocf) && fin(capex) && ocf_end == capex_end ? ocf - capex : NaN;
  put("OSA_Free_Cash_Flow_TTM", fcf);
  double ebitda = fin(op) && fin(da) && op_end == da_end ? op + da : NaN;
  put("OSA_EBITDA_TTM", ebitda);
  double cash_all = fin(cash) ? cash + (fin(stinv) ? stinv : 0.0) : NaN;
  put("OSA_Cash", cash_all);
  put("OSA_Debt", debt);
  put("OSA_Equity", equity);
  put("OSA_Shares", shares);
  put("OSA_Digital_Assets", crypto);
  if(debt_none) texts["OSA_Debt"] = "none reported";
  if(fin(rev) && rev > 0) {
    if(fin(gp)) put("OSA_Gross_Margin", gp / rev);
    else if(fin(cogs)) put("OSA_Gross_Margin", (rev - cogs) / rev);
    if(fin(op)) put("OSA_Operating_Margin", op / rev);
    if(fin(ni)) put("OSA_Net_Margin", ni / rev);
    if(fin(fcf)) put("OSA_FCF_Margin", fcf / rev);
  }
  if(fin(rev) && fin(rev_year) && rev_year > 0) put("OSA_Revenue_Growth", rev / rev_year - 1);
  if(fin(ni) && fin(equity)) {
    if(equity > 0) put("OSA_ROE", ni / equity);
    else texts["OSA_ROE"] = "n/a (negative equity)";
  }
  if(fin(ni) && fin(assets.value) && assets.value > 0) put("OSA_ROA", ni / assets.value);
  if(fin(debt) && fin(equity) && !bank) {
    if(equity > 0) put("OSA_Debt_To_Equity", debt / equity);
    else texts["OSA_Debt_To_Equity"] = "n/a (negative equity)";
  }
  if(fin(cur_a) && fin(cur_l) && cur_l > 0) put("OSA_Current_Ratio", cur_a / cur_l);
  if(fin(cash_all) && fin(debt) && debt > 0) put("OSA_Cash_To_Debt", cash_all / debt);
  double cap = fin(price) && fin(shares) ? price * shares : NaN;
  put("OSA_Market_Cap", cap);
  double ev = fin(cap) && fin(debt) && fin(cash_all) ? cap + debt - cash_all : NaN;
  put("OSA_Enterprise_Value", ev);
  if(fin(ev) && fin(ebitda)) {
    if(ebitda > 0) put("OSA_EV_EBITDA", ev / ebitda);
    else texts["OSA_EV_EBITDA"] = "n/a (negative EBITDA)";
  }
  if(fin(price) && fin(eps)) {
    if(eps > 0) put("OSA_PE", price / eps);
    else texts["OSA_PE"] = "n/a (loss)";
  }
  if(fin(price) && fin(equity) && fin(shares) && shares > 0) {
    if(equity > 0) put("OSA_PB", price / (equity / shares));
    else texts["OSA_PB"] = "n/a (negative equity)";
  }
  if(fin(cap) && fin(rev) && rev > 0) put("OSA_PS", cap / rev);
  if(fin(cap) && cap > 0 && fin(fcf)) put("OSA_FCF_Yield", fcf / cap);
  // EPS growth: a percentage from a positive base only (never from a loss)
  double eps_growth = NaN;
  std::string eps_change;
  if(fin(eps) && fin(eps_year)) {
    if(eps_year > 0) {
      eps_growth = eps / eps_year - 1;
      put("OSA_EPS_Growth", eps_growth);
      if(eps < 0) eps_change = "turned to a loss";
    } else
      eps_change = eps > 0 ? "turned profitable" : eps > eps_year * 0.95 ? "loss narrowing" : eps < eps_year * 1.10 ? "loss widening" : "loss steady";
  }
  if(!eps_change.empty()) texts["OSA_EPS_Growth"] = eps_change;
  if(fin(values.value("OSA_PE", NaN)) && fin(eps_growth) && eps_growth > 0) put("OSA_PEG", values["OSA_PE"].get<double>() / (eps_growth * 100));
  else if(fin(eps) && eps <= 0) texts["OSA_PEG"] = "n/a (loss)";
  // the cash runway
  double burn = fin(ocf) ? ocf : fcf;
  double runway = fin(burn) && burn < 0 && fin(cash_all) ? std::max(cash_all, 0.0) / (-burn / 12) : NaN;
  put("OSA_Runway_Months", fin(runway) ? round_to(runway, 1) : NaN);
  if(fin(burn) && burn >= 0) texts["OSA_Runway_Months"] = "not burning cash";
  // OSA's 52 week range
  if(in.high_52w && in.low_52w && fin(price) && *in.high_52w > *in.low_52w)
    put("OSA_52W_Position", (price - *in.low_52w) / (*in.high_52w - *in.low_52w));
  if(in.bar_days && in.bar_days < 200) texts["OSA_52W_Position"] = "since listing (" + std::to_string(in.bar_days) + " sessions)";
  // the analyst view: the upside to the mean target on OSA's price (the target and the recommendation are vendor
  // estimates: they feed the score, their numbers are never shown)
  if(in.target_mean_estimate && fin(price) && price > 0) put("OSA_Target_Upside_Hidden", *in.target_mean_estimate / price - 1);
  if(in.recommendation_estimate) put("OSA_Recommendation_Hidden", *in.recommendation_estimate);

  // ---- the ratios that cannot be computed, and why
  std::string nofile = filings ? "" : "no 10-Q / 10-K in the SEC XBRL company facts yet";
  auto need = [&](const char *ratio, std::initializer_list<std::pair<bool, const char *>> parts) {
    if(values.contains(ratio) || texts.contains(ratio)) return;
    std::string w;
    for(auto &p : parts)
      if(!p.first) w += (w.empty() ? "" : ", ") + std::string(p.second);
    if(!nofile.empty() && w.find("price") == std::string::npos) w = nofile + (w.empty() ? "" : " (" + w + ")");
    nc[ratio] = w.empty() ? "inputs out of range" : w;
  };
  need("OSA_EPS_TTM", {{fin(ni), "no net income of the last 12 months"}, {fin(shares), foreign ? "no count of US listed shares" : "no share count"}});
  need("OSA_PE", {{fin(price), "no price"}, {fin(eps), "no EPS"}});
  need("OSA_PEG", {{fin(eps_year), "no EPS a year earlier"}, {!(fin(eps_growth) && eps_growth <= 0), "EPS not growing"}});
  need("OSA_PB", {{fin(equity), "no equity"}, {fin(shares), "no share count"}});
  need("OSA_PS", {{fin(cap), "no market cap"}, {fin(rev), "no revenue"}});
  need("OSA_Market_Cap", {{fin(price), "no price"}, {fin(shares), "no share count"}});
  need("OSA_Enterprise_Value", {{fin(cap), "no market cap"}, {fin(debt), "no debt figure"}, {fin(cash_all), "no cash figure"}});
  need("OSA_EV_EBITDA", {{fin(ev), "no enterprise value"}, {fin(ebitda), "no EBITDA (operating income + D&A of the same period)"}});
  need("OSA_Free_Cash_Flow_TTM", {{fin(ocf), "no operating cash flow"}, {fin(capex) && ocf_end == capex_end, "no capital spending for the same period"}});
  need("OSA_FCF_Yield", {{fin(fcf), "no free cash flow"}, {fin(cap), "no market cap"}});
  need("OSA_FCF_Margin", {{fin(fcf), "no free cash flow"}, {fin(rev), "no revenue"}});
  need("OSA_ROE", {{fin(ni), "no net income"}, {fin(equity), "no equity"}});
  need("OSA_ROA", {{fin(ni), "no net income"}, {fin(assets.value), "no total assets"}});
  need("OSA_Gross_Margin", {{fin(rev), "no revenue"}, {fin(gp) || fin(cogs), "no gross profit or cost of revenue"}});
  need("OSA_Operating_Margin", {{fin(rev), "no revenue"}, {fin(op), "no operating income"}});
  need("OSA_Net_Margin", {{fin(rev), "no revenue"}, {fin(ni), "no net income"}});
  need("OSA_Revenue_Growth", {{fin(rev), "no revenue"}, {fin(rev_year), "no revenue a year earlier"}});
  need("OSA_EPS_Growth", {{fin(eps), "no EPS"}, {fin(eps_year), "no EPS a year earlier"}});
  need("OSA_Debt_To_Equity", {{fin(debt), "no debt figure"}, {fin(equity), "no equity"}});
  need("OSA_Current_Ratio", {{fin(cur_a), "no current assets"}, {fin(cur_l), "no current liabilities"}});
  need("OSA_Cash_To_Debt", {{fin(cash_all), "no cash figure"}, {fin(debt) && debt > 0, "no debt"}});
  need("OSA_Runway_Months", {{fin(burn), "no operating cash flow"}, {fin(cash_all), "no cash figure"}});
  need("OSA_52W_Position", {{in.bar_days > 0, "no OSA daily bars"}});

  // ---- the EPS context flag (losses only)
  J e = J::object();
  std::string flag, trend;
  J badges = J::array();
  std::string reason;
  if(fin(eps) && eps > 0) {
    e["points"] = 5;
  } else if(!filings) {
    flag = "new listing, limited history";
    reason = "no 10-Q / 10-K filed yet: trailing figures, cash flow and trends cannot be checked";
  } else if(fin(eps) || fin(ni)) {
    bool loss = fin(eps) ? eps < 0 : ni < 0;
    if(loss) {
      double oneoff = (fin(impair) ? impair : 0.0) + (fin(restruct) ? restruct : 0.0);
      double rev_g = values.value("OSA_Revenue_Growth", NaN);
      if(fin(ocf) && ocf > 0 && fin(fcf) && fcf > 0) {
        flag = "loss, cash positive";
        reason = "operating cash flow " + big(ocf) + " and free cash flow " + big(fcf) + " are positive";
      } else if((fin(op) && op > 0 && fin(ni) && ni < 0) || (fin(ni) && ni < 0 && oneoff >= 0.5 * -ni)) {
        flag = "one-time charge";
        reason = fin(op) && op > 0 ? "operating income " + big(op) + " is positive; the loss is below the operating line"
                                   : "impairment and restructuring " + big(oneoff) + " are at least half the loss";
      } else if(fin(rev_g) && rev_g >= 0.20 && ((fin(runway) && runway >= 24) || (fin(burn) && burn >= 0))) {
        flag = "growth stage, funded";
        reason = "revenue +" + p0(rev_g) + " a year, " + (fin(runway) ? fixed(runway, 0) + " months of cash" : std::string("no cash burn"));
      } else if(fin(runway) && runway >= 24) {
        flag = "loss, funded";
        reason = fixed(runway, 0) + " months of cash at the trailing burn";
      } else if(fin(runway)) {
        flag = "loss, burning cash";
        reason = "only " + fixed(runway, 0) + " months of cash at the trailing burn";
      } else if(fin(burn) && burn >= 0) {
        flag = "loss, cash positive";
        reason = "operating cash flow is not negative";
      } else {
        flag = "loss, cash flow unknown";
        reason = "no operating cash flow in the filings";
      }
      // the trend: the trailing EPS against the trailing EPS one quarter and one year earlier (per share, as filed)
      bool last_two_profit = eps_quarters.size() >= 2 && eps_quarters[0].val > 0 && eps_quarters[1].val > 0;
      double rg = values.value("OSA_Revenue_Growth", NaN);
      if(last_two_profit) trend = "turning profitable";
      else if(fin(eps) && fin(eps_prev) && eps_prev < 0 && eps > eps_prev * 0.95) trend = "losses narrowing";
      else if(fin(eps) && fin(eps_year) && eps_year < 0 && eps > eps_year * 0.95) trend = "losses narrowing";
      else if(fin(eps) && fin(eps_prev) && eps < eps_prev * 1.10 && eps_prev < 0)
        trend = fin(rg) && rg < 0 ? "deteriorating" : "loss widening";
      else if(!fin(eps_prev) && !fin(eps_year) && in.forward_eps_estimate && fin(eps)) {
        // no filed trend: the forward estimate may set the flag (its number is never shown)
        if(*in.forward_eps_estimate > 0) trend = "turning profitable";
        else if(*in.forward_eps_estimate > eps) trend = "losses narrowing";
      }
      // badges: how much of the loss is below the operating line, how much is non-cash
      if(fin(ni) && ni < 0 && fin(op) && op < 0 && ni < op) {
        double share = (op - ni) / -ni;
        if(share >= 0.25) badges.push_back("~" + p0(share) + " of loss non-operating");
      }
      double noncash = (fin(sbc) ? sbc : 0.0) + (fin(da) ? da : 0.0) + (fin(impair) ? impair : 0.0);
      if(fin(ni) && ni < 0 && noncash >= 0.5 * -ni) badges.push_back("non-cash costs ~" + p0(std::min(noncash / -ni, 9.99)) + " of loss (stock comp, D&A, impairment)");
      if(fin(crypto) && crypto > 0) badges.push_back("digital asset treasury " + big(crypto));
    }
    if(!flag.empty()) {
      int pts = flag_points(flag) + trend_step(trend);
      e["points"] = std::max(0, std::min(4, pts));
    }
  }
  if(flag == "new listing, limited history" && fin(eps)) e["points"] = flag_points(flag);
  e["flag"] = flag;
  e["trend"] = trend;
  e["badges"] = badges;
  e["why"] = reason;
  std::string label = flag;
  if(!trend.empty()) label += (label.empty() ? "" : "; ") + trend;
  e["label"] = label;

  J out = J::object();
  out["values"] = values;
  out["texts"] = texts;
  out["inputs"] = inputs;
  out["not_computable"] = nc;
  out["eps"] = e;
  out["filings"] = filings;
  return out;
}

const std::vector<std::string> &vendor_ratio_fields() {
  static const std::vector<std::string> v = {"Trailing_EPS", "Forward_EPS", "Trailing_PE", "Forward_PE", "PEG", "Price_To_Book", "Book_Value",
                                             "Price_To_Sales", "EV_To_EBITDA", "ROE", "ROA", "Profit_Margin", "Operating_Margin", "Gross_Margin",
                                             "Revenue_Growth", "Earnings_Growth", "Current_Ratio", "Quick_Ratio", "Debt_To_Equity",
                                             "Free_Cash_Flow", "EBITDA", "Total_Cash", "Total_Debt", "Enterprise_Value", "Dividend_Yield",
                                             "Payout_Ratio", "Target_Mean", "Target_High", "Target_Low", "Recommendation_Mean", "Target_Upside"};
  return v;
}

namespace {
struct Step {
  double lo;   // value >= lo (with lo_open: value > lo)
  bool lo_open;
  int points;
  const char *words;
};
J check(const char *cat, const char *name, const std::string &vendor, int max) {
  J r = J::object();
  r["Category"] = cat;
  r["Check"] = name;
  r["Value"] = vendor;
  r["OSA_Calc"] = "";
  r["Points"] = nullptr;
  r["Max"] = max;
  r["Verdict"] = "no data";
  return r;
}
std::string vtext(const J &row, const char *k, std::string (*fmt)(double)) {
  double v = num_field(row, k);
  return fin(v) ? fmt(v) : "";
}
std::string c0(double v) { return commas(fixed(v, 0)); }
}  // namespace

J osa_check_rows(const J &calc, const J &row) {
  const J &v = calc["values"];
  const J &t = calc["texts"];
  const J &e = calc["eps"];
  J out = J::array();
  auto val = [&](const char *k) { return v.contains(k) ? v[k].get<double>() : NaN; };
  auto txt = [&](const char *k) { return t.contains(k) ? t[k].get<std::string>() : std::string(); };
  // a graded check: steps high to low; else_words with 0 points
  auto graded = [&](J r, double x, std::string shown, const std::vector<Step> &steps, const char *else_words) {
    r["OSA_Calc"] = shown;
    for(auto &s : steps)
      if(s.lo_open ? x > s.lo : x >= s.lo) {
        r["Points"] = s.points;
        r["Verdict"] = s.words;
        return r;
      }
    r["Points"] = 0;
    r["Verdict"] = else_words;
    return r;
  };
  auto na = [&](J r, const std::string &why) {
    r["OSA_Calc"] = why;
    r["Verdict"] = why;
    r["Applies"] = false;
    return r;
  };
  auto nodata = [&](J r, const std::string &why) {
    if(!why.empty()) r["Verdict"] = "no data (" + why + ")";
    return r;
  };
  const J &nc = calc["not_computable"];
  auto ncw = [&](const char *k) { return nc.contains(k) ? nc[k].get<std::string>() : std::string(); };

  // Profitability 25
  {
    J r = check("Profitability", "EPS (ttm)", vtext(row, "Trailing_EPS", f2), 5);
    double eps = val("OSA_EPS_TTM");
    std::string label = e.value("label", "");
    if(fin(eps) && eps > 0) {
      r["OSA_Calc"] = f2(eps);
      r["Points"] = 5;
      r["Verdict"] = "profitable";
    } else if(fin(eps) && e.contains("points")) {
      r["OSA_Calc"] = f2(eps);
      r["Points"] = e["points"];
      r["Verdict"] = "loss: " + label + (e.value("why", "").empty() ? "" : " (" + e["why"].get<std::string>() + ")");
    } else r = nodata(r, label.empty() ? ncw("OSA_EPS_TTM") : label);
    out.push_back(r);
  }
  {
    J r = check("Profitability", "EPS trend", "", 5);
    double eps = val("OSA_EPS_TTM"), g = val("OSA_EPS_Growth");
    std::string ch = txt("OSA_EPS_Growth"), trend = e.value("trend", "");
    if(fin(eps) && eps > 0 && fin(g)) {
      r["OSA_Calc"] = (g >= 0 ? "+" : "") + p1(g) + " a year";
      r["Points"] = g > 0 ? 5 : 2;
      r["Verdict"] = g > 0 ? "earnings growing" : "profitable, not growing";
    } else if(fin(eps) && eps > 0 && ch == "turned profitable") {
      r["OSA_Calc"] = ch;
      r["Points"] = 5;
      r["Verdict"] = ch;
    } else if(!trend.empty() || !ch.empty()) {
      std::string w = trend.empty() ? ch : trend;
      int p = w == "turning profitable" ? 4 : w == "losses narrowing" || w == "loss narrowing" ? 3
            : w == "loss steady" ? 1 : 0;
      r["OSA_Calc"] = w;
      r["Points"] = p;
      r["Verdict"] = w;
    } else if(fin(eps) && eps < 0 && e.contains("points")) {
      r["OSA_Calc"] = "steady";
      r["Points"] = 1;
      r["Verdict"] = "loss steady";
    } else r = nodata(r, ncw("OSA_EPS_Growth"));
    out.push_back(r);
  }
  {
    J r = check("Profitability", "Return on equity", vtext(row, "ROE", p1), 8);
    double x = val("OSA_ROE");
    if(fin(x)) r = graded(r, x, p1(x), {{.15, false, 8, "excellent (15%+)"}, {.08, false, 5, "good (8%+)"}, {0, true, 2, "low"}}, "negative");
    else if(!txt("OSA_ROE").empty()) r = na(r, txt("OSA_ROE"));
    else r = nodata(r, ncw("OSA_ROE"));
    out.push_back(r);
  }
  {
    J r = check("Profitability", "Net profit margin", vtext(row, "Profit_Margin", p1), 7);
    double x = val("OSA_Net_Margin");
    if(fin(x)) r = graded(r, x, p1(x), {{.15, false, 7, "high (15%+)"}, {.05, false, 4, "healthy (5%+)"}, {0, true, 2, "thin"}}, "negative");
    else r = nodata(r, ncw("OSA_Net_Margin"));
    out.push_back(r);
  }
  // Valuation 25
  {
    J r = check("Valuation", "P/E (ttm)", vtext(row, "Trailing_PE", f2), 8);
    double x = val("OSA_PE");
    if(fin(x))
      r = graded(r, -x, f2(x), {{-15, false, 8, "cheap (15 or less)"}, {-25, false, 5, "fair (25 or less)"}, {-40, false, 2, "expensive (40 or less)"}},
                 "very expensive");
    else if(!txt("OSA_PE").empty()) r = na(r, txt("OSA_PE"));
    else r = nodata(r, ncw("OSA_PE"));
    out.push_back(r);
  }
  {
    J r = check("Valuation", "PEG ratio", vtext(row, "PEG", f2), 7);
    double x = val("OSA_PEG"), g = val("OSA_EPS_Growth"), eps = val("OSA_EPS_TTM");
    if(fin(x))
      r = graded(r, -x, f2(x), {{-1, false, 7, "growth at a fair price (1 or less)"}, {-2, false, 4, "fair (2 or less)"}, {-3, false, 1, "rich"}},
                 "expensive for its growth");
    else if(fin(eps) && eps > 0 && fin(g) && g <= 0) {
      r["OSA_Calc"] = "no EPS growth";
      r["Points"] = 0;
      r["Verdict"] = "no earnings growth";
    } else if(!txt("OSA_PEG").empty()) r = na(r, txt("OSA_PEG"));
    else r = nodata(r, ncw("OSA_PEG"));
    out.push_back(r);
  }
  {
    J r = check("Valuation", "Price / book", vtext(row, "Price_To_Book", f2), 5);
    double x = val("OSA_PB");
    if(fin(x)) r = graded(r, -x, f2(x), {{-3, false, 5, "reasonable (3 or less)"}, {-6, false, 2, "high"}}, "very high");
    else if(!txt("OSA_PB").empty()) r = na(r, txt("OSA_PB"));
    else r = nodata(r, ncw("OSA_PB"));
    out.push_back(r);
  }
  {
    J r = check("Valuation", "EV / EBITDA", vtext(row, "EV_To_EBITDA", f2), 5);
    double x = val("OSA_EV_EBITDA");
    if(fin(x)) r = graded(r, -x, f2(x), {{-10, false, 5, "cheap (10 or less)"}, {-20, false, 2, "fair (20 or less)"}}, "expensive");
    else if(!txt("OSA_EV_EBITDA").empty()) {
      r["OSA_Calc"] = txt("OSA_EV_EBITDA");
      r["Points"] = 0;
      r["Verdict"] = "negative EBITDA";
    } else r = nodata(r, ncw("OSA_EV_EBITDA"));
    out.push_back(r);
  }
  // Financial health 25
  {
    J r = check("Financial health", "Debt / equity", vtext(row, "Debt_To_Equity", f2), 10);
    double x = val("OSA_Debt_To_Equity");
    if(fin(x))
      r = graded(r, -x, f2(x) + (txt("OSA_Debt") == "none reported" ? " (no debt reported)" : ""),
                 {{-0.5, true, 10, "low debt"}, {-1, true, 7, "moderate debt"}, {-2, true, 3, "high debt"}}, "very high debt");
    else if(!txt("OSA_Debt_To_Equity").empty()) r = na(r, txt("OSA_Debt_To_Equity"));
    else r = nodata(r, ncw("OSA_Debt_To_Equity"));
    out.push_back(r);
  }
  {
    J r = check("Financial health", "Current ratio", vtext(row, "Current_Ratio", f2), 7);
    double x = val("OSA_Current_Ratio");
    if(fin(x)) r = graded(r, x, f2(x), {{1.5, false, 7, "strong (1.5+)"}, {1, false, 4, "adequate (1+)"}}, "short term bills exceed short term assets");
    else r = nodata(r, ncw("OSA_Current_Ratio"));
    out.push_back(r);
  }
  {
    J r = check("Financial health", "Free cash flow", vtext(row, "Free_Cash_Flow", c0), 8);
    double x = val("OSA_Free_Cash_Flow_TTM"), runway = val("OSA_Runway_Months"), crypto = val("OSA_Digital_Assets");
    std::string dat = fin(crypto) && crypto > 0 ? "; digital asset treasury " + big(crypto) + " (not counted as cash)" : "";
    if(fin(x)) {
      r["OSA_Calc"] = big(x);
      if(x > 0) {
        r["Points"] = 8;
        r["Verdict"] = "positive";
      } else if(fin(runway)) {
        r["Points"] = runway >= 24 ? 3 : runway >= 12 ? 1 : 0;
        r["Verdict"] = std::string(runway >= 24 ? "burning cash, funded" : "burning cash") + " (" + fixed(runway, 0) + " months of cash)" + dat;
      } else {
        r["Points"] = 0;
        r["Verdict"] = "burning cash" + dat;
      }
    } else if(!txt("OSA_Free_Cash_Flow_TTM").empty()) r = na(r, txt("OSA_Free_Cash_Flow_TTM"));
    else r = nodata(r, ncw("OSA_Free_Cash_Flow_TTM"));
    out.push_back(r);
  }
  // Growth 15
  {
    J r = check("Growth", "Revenue growth", vtext(row, "Revenue_Growth", p1), 8);
    double x = val("OSA_Revenue_Growth");
    if(fin(x)) r = graded(r, x, p1(x), {{.15, false, 8, "fast (15%+)"}, {.05, false, 5, "steady (5%+)"}, {0, true, 2, "slow"}}, "shrinking");
    else r = nodata(r, ncw("OSA_Revenue_Growth"));
    out.push_back(r);
  }
  {
    J r = check("Growth", "Earnings growth", vtext(row, "Earnings_Growth", p1), 7);
    double x = val("OSA_EPS_Growth");
    std::string ch = txt("OSA_EPS_Growth");
    if(fin(x) && ch.empty()) r = graded(r, x, p1(x), {{.15, false, 7, "fast (15%+)"}, {0, true, 3, "growing"}}, "shrinking");
    else if(!ch.empty()) {   // from a loss (or into one): words, never a percentage
      r["OSA_Calc"] = ch;
      r["Points"] = ch == "turned profitable" ? 7 : ch == "loss narrowing" ? 3 : ch == "loss steady" ? 1 : 0;
      r["Verdict"] = ch;
    } else r = nodata(r, ncw("OSA_EPS_Growth"));
    out.push_back(r);
  }
  // Analyst view 10: the vendor's estimates, scored on OSA's price, never shown
  {
    J r = check("Analyst view", "Upside to mean target", vtext(row, "Target_Upside", p1), 6);
    double x = val("OSA_Target_Upside_Hidden");
    if(fin(x)) r = graded(r, x, "hidden (analyst estimate)", {{.20, false, 6, "large (20%+)"}, {.05, false, 3, "some (5%+)"}, {0, true, 1, "small"}},
                          "price is above the target");
    out.push_back(r);
  }
  {
    J r = check("Analyst view", "Recommendation (1 buy - 5 sell)", vtext(row, "Recommendation_Mean", [](double x) { return fixed(x, 1); }), 4);
    double x = val("OSA_Recommendation_Hidden");
    if(fin(x)) r = graded(r, -x, "hidden (analyst estimate)", {{-2, false, 4, "buy"}, {-3, false, 2, "hold"}}, "sell");
    out.push_back(r);
  }
  return out;
}

std::pair<J, J> osa_score(const J &calc, const J &row, double min_coverage) {
  J rows = osa_check_rows(calc, row);
  long long available = 0, earned = 0, total = 0, na = 0;
  for(auto &r : rows) {
    total += r["Max"].get<long long>();
    if(r.contains("Applies") && !r["Applies"].get<bool>()) na += r["Max"].get<long long>();
    else if(!r["Points"].is_null()) {
      available += r["Max"].get<long long>();
      earned += r["Points"].get<long long>();
    }
  }
  double score = available ? round_to(100.0 * static_cast<double>(earned) / static_cast<double>(available), 1) : NaN;
  double coverage = static_cast<double>(available + na) / static_cast<double>(total);
  J out = J::object();
  out["FAM_Score"] = fin(score) ? J(score) : J(NaN);
  std::string rating = "Limited data";
  if(available && coverage >= min_coverage) rating = score >= 70 ? "Strong" : score >= 50 ? "Fair" : score >= 30 ? "Weak" : "Poor";
  out["FAM_Rating"] = rating;
  out["FAM_Points"] = earned;
  out["FAM_Points_Available"] = available;
  out["Coverage"] = round_to(coverage, 2);
  for(const char *cat : {"Profitability", "Valuation", "Financial health", "Growth", "Analyst view"}) {
    long long cmax = 0, pts = 0;
    for(auto &r : rows)
      if(!r["Points"].is_null() && r["Category"] == cat) {
        cmax += r["Max"].get<long long>();
        pts += r["Points"].get<long long>();
      }
    std::string key = std::string("Score_") + cat;
    std::replace(key.begin(), key.end(), ' ', '_');
    out[key] = cmax ? J(round_to(100.0 * static_cast<double>(pts) / static_cast<double>(cmax), 0)) : J(NaN);
  }
  out["FAM_Confidence"] = coverage < 0.7 ? "low" : "normal";
  return {out, rows};
}

std::pair<J, J> osa_toxic(const J &signals_in, const J &calc, const J &row) {
  const J &v = calc["values"];
  auto val = [&](const char *k) { return v.contains(k) ? v[k].get<double>() : NaN; };
  double de = val("OSA_Debt_To_Equity"), debt = val("OSA_Debt"), cap = val("OSA_Market_Cap"), runway = val("OSA_Runway_Months");
  double current = val("OSA_Current_Ratio"), equity = val("OSA_Equity"), ebitda = val("OSA_EBITDA_TTM"), fcf = val("OSA_Free_Cash_Flow_TTM");
  double crypto = val("OSA_Digital_Assets");
  if(!fin(cap)) cap = num_field(row, "Market_Cap");   // a raw count of the profile
  bool not_burning = calc["texts"].value("OSA_Runway_Months", "") == "not burning cash";
  bool leverage = (fin(de) && de >= 0.1) || (fin(debt) && fin(cap) && cap > 0 && debt > cap);
  bool weak_liq = fin(current) && current < 1;
  bool short_runway = fin(runway) && runway < 24;
  auto facts = [&]() {
    std::string s;
    if(fin(de)) s += "D/E " + f2(de);
    else if(fin(debt) && debt == 0) s += "no debt reported";
    if(fin(current)) s += (s.empty() ? "" : ", ") + std::string("current ratio ") + f2(current);
    if(fin(runway)) s += (s.empty() ? "" : ", ") + fixed(runway, 0) + " months of cash";
    else if(not_burning) s += (s.empty() ? "" : ", ") + std::string("not burning cash");
    return s.empty() ? std::string("no filed balance sheet to check leverage, liquidity or runway") : s;
  };
  J signals = J::array();
  std::vector<std::string> watch;
  for(auto s : signals_in) {
    std::string name = s.value("Signal", "");
    bool hit = s["Hit"].is_boolean() && s["Hit"].get<bool>();
    if(name == "Negative shareholders' equity" && fin(equity)) {
      hit = equity < 0;
      s["Hit"] = hit;
      s["Value"] = hit ? "liabilities exceed assets" : "positive";
    }
    if(name == "Cash runway under 12 months" && (fin(runway) || not_burning)) {
      hit = fin(runway) && runway < 12;
      s["Hit"] = hit;
      s["Value"] = fin(runway) ? fixed(runway, 1) + " months" : "not burning cash";
      if(fin(crypto) && crypto > 0) s["Value"] = s["Value"].get<std::string>() + "; digital asset treasury " + big(crypto) + " not counted";
    }
    if(name == "Altman Z'' under 1.1" && hit && !(leverage || short_runway)) {
      s["Hit"] = false;
      s["Watch"] = true;
      watch.push_back("Altman Z'' " + s.value("Value", "") + " without leverage or a short runway (" + facts() + ")");
    } else if(name == "Negative shareholders' equity" && hit && !(weak_liq || short_runway)) {
      s["Hit"] = false;
      s["Watch"] = true;
      watch.push_back("negative equity without weak liquidity or a short runway (" + facts() + ")");
    }
    if(s.value("Group", "") == "Warning sign") {
      if(name == "Current ratio under 1" && fin(current)) {
        s["Hit"] = current < 1;
        s["Value"] = f2(current);
      } else if(name == "Negative EBITDA and free cash flow" && fin(ebitda) && fin(fcf)) {
        s["Hit"] = ebitda < 0 && fcf < 0;
        s["Value"] = "EBITDA " + big(ebitda) + ", FCF " + big(fcf);
      } else if(name == "Debt above the market cap" && fin(debt) && fin(cap)) {
        s["Hit"] = cap > 0 && debt > cap;
        s["Value"] = big(debt) + " vs " + big(cap);
      } else if(name == "Market cap under $25M" && fin(cap)) {
        s["Hit"] = 0 < cap && cap < 25e6;
        s["Value"] = big(cap);
      }
    }
    signals.push_back(s);
  }
  std::map<std::string, int> hits;
  for(auto &sg : signals)
    if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>()) hits[sg["Group"].get<std::string>()]++;
  int severe = hits["Severe distress"] + hits["Delisting"];
  std::string status;
  if((hits["Reverse split"] && severe) || severe >= 2) status = "Toxic";
  else if(hits["Reverse split"] || severe || hits["Warning sign"] >= 2) status = "At risk";
  else if(!watch.empty()) status = "Watch";
  std::string reasons;
  for(auto &sg : signals) {
    if(!(sg["Hit"].is_boolean() && sg["Hit"].get<bool>()) || sg["Group"] == "Warning sign") continue;
    std::string val_ = sg["Value"].get<std::string>();
    reasons += (reasons.empty() ? "" : "; ") + sg["Signal"].get<std::string>() + (val_.empty() ? "" : " (" + val_ + ")");
  }
  if(!status.empty() && hits["Warning sign"]) {
    std::string warns;
    for(auto &sg : signals)
      if(sg["Hit"].is_boolean() && sg["Hit"].get<bool>() && sg["Group"] == "Warning sign") warns += (warns.empty() ? "" : ", ") + sg["Signal"].get<std::string>();
    reasons = reasons.empty() ? "warning signs: " + warns : reasons + "; warning signs: " + warns;
  }
  if(!status.empty() && !watch.empty()) {
    std::string w;
    for(auto &x : watch) w += (w.empty() ? "" : "; ") + x;
    reasons = reasons.empty() ? "watch: " + w : reasons + "; watch: " + w;
  }
  J fields = J::object();
  fields["Toxic_Status"] = status;
  fields["Toxic_Reasons"] = status.empty() ? "" : reasons;
  if(fin(runway)) fields["Cash_Runway_Months"] = runway;
  return {fields, signals};
}

void apply_osa(J &answer, const CalcInputs &in, double min_coverage, bool drives) {
  J calc = osa_calc(in);
  J &row = answer["row"];
  auto sc = osa_score(calc, row, min_coverage);
  auto tx = osa_toxic(answer["signals"], calc, row);
  calc["score"] = sc.first;
  calc["drives"] = drives;
  if(drives) {
    for(auto it = sc.first.begin(); it != sc.first.end(); ++it) row[it.key()] = it.value();
  } else {
    // A411: the plans follow the profile's score; OSA's ratios stand beside it (the OSA calc column, osa_calc.score)
    double coverage = num_field(row, "Coverage"), score = num_field(row, "FAM_Score");
    row["FAM_Confidence"] = !fin(coverage) || coverage < 0.7 ? "low" : "normal";
    if(row.value("FAM_Rating", J()) == "Toxic")   // the toxic grade is given again below
      row["FAM_Rating"] = !fin(score) || !fin(coverage) || coverage < min_coverage ? "Limited data"
                          : score >= 70 ? "Strong" : score >= 50 ? "Fair" : score >= 30 ? "Weak" : "Poor";
    J checks = answer["checks"];
    for(auto &c : checks) {
      c["OSA_Calc"] = "";
      for(auto &o : sc.second)
        if(o["Check"] == c["Check"]) c["OSA_Calc"] = o["OSA_Calc"];
    }
    sc.second = checks;
  }
  for(auto it = tx.first.begin(); it != tx.first.end(); ++it) row[it.key()] = it.value();
  if(row["Toxic_Status"] == "Toxic") row["FAM_Rating"] = "Toxic";
  row["EPS_Flag"] = calc["eps"]["label"];
  J badges = calc["eps"]["badges"];
  std::string b;
  for(auto &x : badges) b += (b.empty() ? "" : "; ") + x.get<std::string>();
  row["EPS_Flag_Notes"] = b;
  for(auto it = calc["values"].begin(); it != calc["values"].end(); ++it)
    if(it.key().find("_Hidden") == std::string::npos) row[it.key()] = it.value();
  answer["checks"] = sc.second;
  answer["signals"] = tx.second;
  answer["osa_calc"] = calc;
}

}  // namespace osa::market::famfund
