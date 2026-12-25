// SPDX-License-Identifier: GPL-3.0-or-later
// OSA's own company ratios, the EPS context flag and the A219 FAM score (CHANGELOG A219, cpp/src/data/market/fam_calc.h,
// docs/market_data.md "OSA-calculated ratios"). No network: tests/fixtures/fam_calc_2026-12-21:
//   cache/    the FAM cache entries of ANT (12/21), MARA and AI (12/18) as the old OSA's parity score wrote them (copied
//             read-only; ANT's company name left out: the fixtures name tickers only)
//   edgar/    the SEC XBRL companyfacts of each (fetched once on 12/22 for the fixture, trimmed to the tags the readers
//             use and to periods from 2023; the entity names left out), CIKs from the SEC ticker map
//   bars/     OSA's daily bars of each (the last 260 sessions of the FAM history file of 12/21)
//   profile/  the raw count of the company profile each used (shares outstanding)
// The goldens: ANT (a new listing: no 10-Q / 10-K in XBRL yet), MARA (a loss, burning cash, levered: stays At risk)
// and AI (a loss, funded, losses narrowing, no leverage: Altman Z'' is a Watch, not At risk).
#include <cmath>
#include <iostream>
#include <set>

#include "fam_calc.h"
#include "hold_famreport.h"
#include "json_io.h"
#include "test_main.h"

using namespace osa::market::famfund;
using osa::read_text;

namespace {
const std::string FIX = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/fam_calc_2026-12-21/";
J jfx(const std::string &name) {
  std::string t;
  read_text(FIX + name, t);
  return J::parse(t);
}
const Day TODAY = day_of_ymd(2026, 12, 21);

struct Golden {
  J before, after, facts, calc;
};
Golden golden(const std::string &t, const std::function<void(J &row, J &profile)> &edit = nullptr, bool drives = true) {
  Golden g;
  g.before = jfx("cache/" + t + ".json");
  g.facts = jfx("edgar/" + t + ".json");
  J bars = jfx("bars/" + t + ".json"), profile = jfx("profile/" + t + ".json");
  J answer = J::object();
  answer["row"] = g.before["row"];
  answer["checks"] = g.before["checks"];
  answer["signals"] = g.before["signals"];
  if(edit) edit(answer["row"], profile);
  apply_osa(answer, calc_inputs(&g.facts, TODAY, bars, profile, answer["row"]), 0.5, drives);
  g.after = answer;
  g.calc = answer["osa_calc"];
  return g;
}
double v(const Golden &g, const char *k) { return g.calc["values"].contains(k) ? g.calc["values"][k].get<double>() : std::nan(""); }
std::string row_s(const J &e, const char *k) { return e["row"].contains(k) && e["row"][k].is_string() ? e["row"][k].get<std::string>() : ""; }
double row_d(const J &e, const char *k) { return e["row"].contains(k) && e["row"][k].is_number() ? e["row"][k].get<double>() : std::nan(""); }
const J *check_of(const J &e, const std::string &name) {
  for(auto &c : e["checks"])
    if(c["Check"] == name) return &c;
  return nullptr;
}
bool near(double a, double b, double tol) { return std::fabs(a - b) <= tol; }
// the before / after line of the report
void show(const std::string &t, const Golden &g) {
  std::cerr << t << " before: " << row_d(g.before, "FAM_Score") << " " << row_s(g.before, "FAM_Rating") << " / " << row_s(g.before, "Toxic_Status")
            << " coverage " << row_d(g.before, "Coverage") << "\n"
            << t << " after:  " << row_d(g.after, "FAM_Score") << " " << row_s(g.after, "FAM_Rating") << " / " << row_s(g.after, "Toxic_Status")
            << " coverage " << row_d(g.after, "Coverage") << " confidence " << row_s(g.after, "FAM_Confidence") << " flag '"
            << row_s(g.after, "EPS_Flag") << "' notes '" << row_s(g.after, "EPS_Flag_Notes") << "'\n   reasons: " << row_s(g.after, "Toxic_Reasons") << "\n";
  for(auto &c : g.after["checks"]) std::cerr << "   " << c["Check"].get<std::string>() << " | " << c["OSA_Calc"].get<std::string>() << " | " << c["Points"] << "/" << c["Max"] << " | " << c["Verdict"].get<std::string>() << "\n";
}

// a synthetic company: 8 quarters (oldest first) of net income, revenue, operating cash flow, operating income and
// EPS, quarterly capex, one balance sheet. Values in millions.
struct Synth {
  std::vector<double> ni, rev, ocf, op, eps;
  double capex = 1, cash = 1000, debt = 0, equity = 2000, cur_a = 2000, cur_l = 500, assets = 4000, impair = 0;
};
J synth_facts(const Synth &s) {
  static const char *ends[] = {"2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"};
  static const char *starts[] = {"2024-10-01", "2025-01-01", "2025-04-01", "2025-07-01", "2025-10-01", "2026-01-01", "2026-04-01", "2026-07-01"};
  J g = J::object();
  auto dur = [&](const char *tag, const std::vector<double> &q, const char *unit = "USD", double scale = 1e6) {
    J rows = J::array();
    for(size_t i = 0; i < q.size(); i++)
      rows.push_back({{"start", starts[i]}, {"end", ends[i]}, {"val", q[i] * scale}, {"form", "10-Q"}, {"filed", "2026-11-01"}});
    g[tag]["units"][unit] = rows;
  };
  auto inst = [&](const char *tag, double x) {
    g[tag]["units"]["USD"] = J::array({{{"end", "2026-09-30"}, {"val", x * 1e6}, {"form", "10-Q"}, {"filed", "2026-11-01"}}});
  };
  dur("NetIncomeLoss", s.ni);
  dur("Revenues", s.rev);
  dur("NetCashProvidedByUsedInOperatingActivities", s.ocf);
  dur("OperatingIncomeLoss", s.op);
  dur("EarningsPerShareDiluted", s.eps, "USD/shares", 1);
  dur("PaymentsToAcquirePropertyPlantAndEquipment", std::vector<double>(8, s.capex));
  dur("AssetImpairmentCharges", {0, 0, 0, 0, 0, 0, 0, s.impair});
  inst("CashAndCashEquivalentsAtCarryingValue", s.cash);
  inst("LongTermDebt", s.debt);
  inst("StockholdersEquity", s.equity);
  inst("AssetsCurrent", s.cur_a);
  inst("LiabilitiesCurrent", s.cur_l);
  inst("Assets", s.assets);
  return J{{"cik", 1}, {"facts", {{"us-gaap", g}}}};
}
J synth_calc(const Synth &s, const std::function<void(J &facts, CalcInputs &in)> &edit = nullptr) {
  J f = synth_facts(s);
  CalcInputs in;
  in.facts = &f;
  in.today = TODAY;
  in.price = 10;
  in.price_from = "OSA daily bars";
  in.profile_shares = 100e6;
  if(edit) edit(f, in);
  return osa_calc(in);
}
}  // namespace

// ---- identities: the CIKs of the SEC ticker map (ANT 2130357, MARA 1507605, AI 1577526)
TEST(golden_identities_from_the_sec_ticker_map) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- hand-checked: AI (fiscal year to April 30). TTM = FY to 2026-04-30 + 6 months to 2026-10-31 - 6 months to
// 2025-10-31: revenue 250.268 + 105.620 - 145.408 = 210.480M; operating cash flow -190.228 - 21.886 + 80.031 =
// -132.083M; capital spending 1.908 + 0.008 - 1.146 = 0.770M, free cash flow -132.853M; diluted EPS by quarter
// -0.94 (Q3 FY26: -2.56 + 1.62), -0.79 (Q4: -3.35 + 2.56), -0.60, -0.52 = -2.85; the trailing EPS a quarter earlier
// -0.75 - 0.94 - 0.79 - 0.60 = -3.08: losses narrowing. Equity 659.877M (2026-10-31): ROE -425.9 / 659.9 = -64.5%.
TEST(ai_hand_checked_ttm) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the goldens, before (the parity score of the cache) and after (A219)
TEST(golden_ant_new_listing) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(golden_mara_burning_cash_stays_at_risk) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(golden_ai_funded_watch) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- no vendor ratio reaches an OSA value: every vendor ratio field of the row set to a sentinel changes nothing
// OSA computes (the analyst target / recommendation are estimates scored hidden: their points may move, never a
// shown value), and no OSA ratio equals the vendor's number of the same ratio (full precision)
TEST(vendor_ratios_never_reach_osa_values) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the scoring rules
TEST(loss_makes_pe_and_peg_na_not_zero) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(no_growth_percent_from_a_loss) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(negative_equity_ratios_na) {
  Synth s{{-50, -50, -50, -50, -40, -40, -40, -40}, {100, 100, 100, 100, 100, 100, 100, 100}, {-10, -10, -10, -10, -10, -10, -10, -10},
          {-30, -30, -30, -30, -30, -30, -30, -30}, {-.5, -.5, -.5, -.5, -.4, -.4, -.4, -.4}};
  s.equity = -500;
  s.debt = 800;
  J c = synth_calc(s);
  CHECK_EQ(c["texts"]["OSA_Debt_To_Equity"].get<std::string>(), std::string("n/a (negative equity)"));
  CHECK_EQ(c["texts"]["OSA_ROE"].get<std::string>(), std::string("n/a (negative equity)"));
  CHECK_EQ(c["texts"]["OSA_PB"].get<std::string>(), std::string("n/a (negative equity)"));
  J row = J::object();
  auto rows = osa_check_rows(c, row);
  for(auto &r : rows)
    if(r["Check"] == "Debt / equity") CHECK_EQ(r["OSA_Calc"].get<std::string>(), std::string("n/a (negative equity)"));
}

// ---- the EPS flag: one synthetic company per flag (8 quarters, values in millions)
TEST(eps_flag_cash_positive) {
  Synth s{{-10, -10, -10, -10, -10, -10, -10, -10}, {100, 100, 100, 100, 100, 100, 100, 100}, {20, 20, 20, 20, 20, 20, 20, 20},
          {-5, -5, -5, -5, -5, -5, -5, -5}, {-.1, -.1, -.1, -.1, -.1, -.1, -.1, -.1}};
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["flag"].get<std::string>(), std::string("loss, cash positive"));
  CHECK_EQ(c["eps"]["points"].get<int>(), 4);
}
TEST(eps_flag_one_time_charge) {
  Synth s{{10, 10, 10, 10, 10, 10, 10, -200}, {100, 100, 100, 100, 100, 100, 100, 100}, {-5, -5, -5, -5, -5, -5, -5, -5},
          {12, 12, 12, 12, 12, 12, 12, 12}, {.1, .1, .1, .1, .1, .1, .1, -2}};
  s.impair = 190;
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["flag"].get<std::string>(), std::string("one-time charge"));
  CHECK(c["eps"]["points"].get<int>() >= 2);
}
TEST(eps_flag_growth_stage_funded) {
  Synth s{{-20, -20, -20, -20, -20, -20, -20, -20}, {50, 55, 60, 65, 80, 90, 100, 110}, {-10, -10, -10, -10, -10, -10, -10, -10},
          {-20, -20, -20, -20, -20, -20, -20, -20}, {-.2, -.2, -.2, -.2, -.2, -.2, -.2, -.2}};
  s.cash = 2000;   // 50 months at 40M a year
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["flag"].get<std::string>(), std::string("growth stage, funded"));
  CHECK_EQ(c["eps"]["points"].get<int>(), 3);
}
TEST(eps_flag_burning_cash_and_deteriorating) {
  Synth s{{-10, -10, -10, -10, -20, -30, -40, -50}, {100, 100, 100, 100, 90, 80, 70, 60}, {-30, -30, -30, -30, -30, -30, -30, -30},
          {-10, -10, -10, -10, -20, -30, -40, -50}, {-.1, -.1, -.1, -.1, -.2, -.3, -.4, -.5}};
  s.cash = 100;    // 10 months
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["flag"].get<std::string>(), std::string("loss, burning cash"));
  CHECK_EQ(c["eps"]["trend"].get<std::string>(), std::string("deteriorating"));
  CHECK_EQ(c["eps"]["points"].get<int>(), 0);
}
TEST(eps_flag_turning_profitable) {
  Synth s{{-30, -30, -30, -30, -30, -20, 5, 8}, {100, 100, 100, 100, 100, 100, 100, 100}, {-10, -10, -10, -10, -10, -10, -10, -10},
          {-30, -30, -30, -30, -30, -20, 5, 8}, {-.3, -.3, -.3, -.3, -.3, -.2, .05, .08}};
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["trend"].get<std::string>(), std::string("turning profitable"));
  CHECK_EQ(c["eps"]["flag"].get<std::string>(), std::string("loss, funded"));
  CHECK_EQ(c["eps"]["points"].get<int>(), 4);
}
TEST(profitable_has_no_flag) {
  Synth s{{10, 10, 10, 10, 12, 12, 12, 12}, {100, 100, 100, 100, 110, 110, 110, 110}, {15, 15, 15, 15, 15, 15, 15, 15},
          {12, 12, 12, 12, 14, 14, 14, 14}, {.1, .1, .1, .1, .12, .12, .12, .12}};
  J c = synth_calc(s);
  CHECK_EQ(c["eps"]["label"].get<std::string>(), std::string(""));
  CHECK(std::fabs(c["values"]["OSA_EPS_Growth"].get<double>() - 0.2) < 1e-9);
  CHECK(std::fabs(c["values"]["OSA_PE"].get<double>() - 10 / 0.48) < 1e-9);
}

// ---- A411: the wrong ratios of 12/22 (SHEL and TSM: a depositary share; BKNG, APH: a split; BP: last year's result as
// the trailing one; HDB: a profile's year over a filed one; C: a bank "burning cash")
const Synth PROFIT{{100, 100, 100, 100, 110, 110, 110, 110}, {1000, 1000, 1000, 1000, 1100, 1100, 1100, 1100}, {150, 150, 150, 150, 150, 150, 150, 150},
                   {120, 120, 120, 120, 140, 140, 140, 140}, {1, 1, 1, 1, 1.1, 1.1, 1.1, 1.1}};
double val_of(const J &c, const char *k) { return c["values"].contains(k) ? c["values"][k].get<double>() : std::nan(""); }
TEST(split_after_the_filings_is_applied) {
  // 4:1 on 2026-11-15, after every filing (2026-11-01): 4.40 as filed is 1.10 a share of today
  J c = synth_calc(PROFIT, [](J &f, CalcInputs &in) {
    f["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"] =
        J::array({{{"end", "2026-10-25"}, {"val", 100e6}, {"form", "10-Q"}, {"filed", "2026-11-01"}, {"accn", "a"}}});
    in.splits = {{"2020-01-02", 2.0}, {"2026-11-15", 4.0}};
  });
  CHECK(near(val_of(c, "OSA_EPS_TTM"), 1.1, 1e-9));
  CHECK(near(val_of(c, "OSA_PE"), 10 / 1.1, 1e-9));
  CHECK_EQ(val_of(c, "OSA_Shares"), 400e6);
  CHECK(near(val_of(c, "OSA_EPS_Growth"), 0.1, 1e-9));   // both years on today's shares
}
TEST(split_between_the_filings_is_applied_to_the_old_ones) {
  // the first 6 quarters filed before a 10:1 split, the last 2 after it (already in new shares)
  Synth s = PROFIT;
  for(size_t i = 6; i < 8; i++) s.eps[i] = 0.11;
  J c = synth_calc(s, [](J &f, CalcInputs &in) {
    J &rows = f["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"];
    for(size_t i = 0; i < 6; i++) rows[i]["filed"] = "2026-05-01";
    in.splits = {{"2026-06-10", 10.0}};
  });
  CHECK(near(val_of(c, "OSA_EPS_TTM"), 0.44, 1e-9));
  CHECK(near(val_of(c, "OSA_EPS_Growth"), 0.1, 1e-9));
}
TEST(depositary_share_uses_the_us_share_count) {
  // a 20-F filer: 400M ordinary shares and 1.10 a quarter an ordinary share; the US count is 100M (4 ordinary each)
  auto edit = [](J &f, CalcInputs &) {
    for(auto &tag : f["facts"]["us-gaap"])
      for(auto &u : tag["units"])
        for(auto &r : u) r["form"] = "20-F";
    f["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"] =
        J::array({{{"end", "2026-10-25"}, {"val", 400e6}, {"form", "20-F"}, {"filed", "2026-11-01"}, {"accn", "a"}}});
  };
  J c = synth_calc(PROFIT, edit);
  CHECK_EQ(val_of(c, "OSA_Shares"), 100e6);
  CHECK(near(val_of(c, "OSA_EPS_TTM"), 4.4, 1e-9));   // 440M over 100M
  CHECK(near(val_of(c, "OSA_Market_Cap"), 1e9, 1));
  CHECK(!c["values"].contains("OSA_EPS_Growth"));     // the filed EPS is of an ordinary share: no growth from it
  J n = synth_calc(PROFIT, [&](J &f, CalcInputs &in) {
    edit(f, in);
    in.profile_shares.reset();
  });
  CHECK(!n["values"].contains("OSA_PE") && !n["values"].contains("OSA_Market_Cap"));
  CHECK(n["not_computable"]["OSA_EPS_TTM"].get<std::string>().find("no count of US listed shares") != std::string::npos);
}
TEST(last_years_result_is_not_the_trailing_one) {
  // one annual report to 2025-12-31, read on 2026-12-21: 355 days old
  J c = synth_calc(PROFIT, [](J &f, CalcInputs &) {
    for(const char *t : {"NetIncomeLoss", "Revenues", "NetCashProvidedByUsedInOperatingActivities", "OperatingIncomeLoss"})
      f["facts"]["us-gaap"][t]["units"]["USD"] =
          J::array({{{"start", "2025-01-01"}, {"end", "2025-12-31"}, {"val", 1e6}, {"form", "10-K"}, {"filed", "2026-02-20"}}});
    f["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"] =
        J::array({{{"start", "2025-01-01"}, {"end", "2025-12-31"}, {"val", 0.02}, {"form", "10-K"}, {"filed", "2026-02-20"}}});
  });
  for(const char *k : {"OSA_EPS_TTM", "OSA_PE", "OSA_Revenue_TTM", "OSA_Net_Income_TTM", "OSA_Operating_Margin"}) CHECK(!c["values"].contains(k));
}
TEST(growth_never_mixes_the_profile_with_a_filing) {
  J c = synth_calc(PROFIT, [](J &f, CalcInputs &in) {
    // the filings stop on 2025-12-31 (5 quarters); the profile has a trailing net income and revenue
    auto cut = [](J &rows) { rows.erase(rows.begin() + 5, rows.begin() + 8); };
    for(const char *t : {"NetIncomeLoss", "Revenues"}) cut(f["facts"]["us-gaap"][t]["units"]["USD"]);
    cut(f["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]);
    in.profile_net_income = 2000e6;
    in.profile_revenue = 9000e6;
  });
  CHECK(near(val_of(c, "OSA_EPS_TTM"), 20, 1e-9));
  CHECK(!c["values"].contains("OSA_EPS_Growth") && !c["values"].contains("OSA_Revenue_Growth"));
}
TEST(a_bank_is_not_scored_on_cash_flow) {
  Synth s = PROFIT;
  s.ocf = std::vector<double>(8, -5000);
  s.debt = 9000;
  J c = synth_calc(s, [](J &, CalcInputs &in) { in.industry = "Banks - Diversified"; });
  CHECK(!c["values"].contains("OSA_Free_Cash_Flow_TTM") && !c["values"].contains("OSA_Debt_To_Equity"));
  int na = 0;
  for(auto &r : osa_check_rows(c, J::object()))
    if(r["Check"] == "Free cash flow" || r["Check"] == "Debt / equity") na += !r.value("Applies", true) && r["OSA_Calc"] == "n/a (a bank)";
  CHECK_EQ(na, 2);
}

// ---- A411: the plans' score is the profile's; OSA's stands beside it
TEST(the_profile_score_drives_the_plans) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the report: the OSA calc column and card only in the A219 page (<T>.osa.inc.html); the flag badges
TEST(report_osa_page) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- A224: the web host's copies of the report: no company number as received (no Value column in the check and
// toxic signal tables, no Key numbers card); the OSA calc column and OSA's key numbers stay in the OSA copy
TEST(report_public_copies) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
