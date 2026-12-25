// SPDX-License-Identifier: GPL-3.0-or-later
// test_tam_report: the TAM report data files (cpp/src/data/tamreport) against the old OSA's own output of its main core's
// TAM run of 12/14/2026 20:30:54 (osa_tam_report), cpp/tests/fixtures/tam_report_2026-12-14:
//   <SYM>/<SYM>_{bars,options,summary,gamma_by_strike,catalysts}_20261214_203054.csv   four tickers: AAPL (many
//        contracts), BE (short interest with a prior month, upcoming earnings), WYFI (high short float, a short
//        history), LHAI (no options)
//   all_stocks_summary_20261214_203054.csv   the run's summary file, cut to those four rows
// the old OSA kept no raw answers, so each ticker's inputs are rebuilt from its own output: the bars from the bars CSV,
// the option chains from the options CSV (Unusual, Gamma, GEX dropped and computed again), the short interest and
// float from the summary row, the catalysts from the catalysts CSV (its News rows are left out of the public file:
// they come back as rows with the summary's Latest_Catalyst). The report is then computed and written again and
// compared file by file: byte for byte where the inputs are exact (every options, summary, gamma by strike and
// catalysts file, and the bars of AAPL, BE, WYFI), else field for field: LHAI's bars (a stock under a dollar: the
// bars CSV keeps prices to 4 decimals, so a rebuilt indicator can move in its last digit), and the run's summary file
// cut from the old OSA's 180 rows (a score column was float there, "3.0", from rows with no score).
// Also: the provider chain run on a fake fetcher (the alpaca_contracts / ooa_opra -> yfinance_options fallback is a
// FAIL), the ticker lists, the Yahoo contract frame and the Finviz profile info; A231: the Alpaca option contracts
// (open interest) and snapshots on canned answers (no network): pages, hosts, 429 backoff, timeouts, the deadline,
// the symbol cap, the merge by OCC symbol, the old OSA options file and the public copies with no raw open interest.
// A234: OSA's own implied volatility (Black-Scholes solver round trips, no-solution cases, a BRK-B chain quoted with no
// IV gets Gamma / GEX) and the class share symbol sent to both Alpaca calls.
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

#include "calendar.h"
#include "hold_py.h"
#include "json_io.h"
#include "market_fetch.h"
#include "provider_chain.h"
#include "tam_fixture.h"
#include "tam_inputs.h"
#include "tam_options_alpaca.h"
#include "market_config.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa::tamr;
namespace cal = osa::cal;
namespace data = osa::data;
namespace news = osa::news;
namespace hdata = osa::hdata;
namespace market = osa::market;
using osa::Ts;
namespace fs = std::filesystem;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/tam_report_2026-12-14";
static const std::string STAMP = "20261214_203054", GENERATED = "2026-12-14 20:30:54", TODAY = "2026-12-14";
static const std::vector<std::string> TICKERS = {"WYFI", "BE", "AAPL", "LHAI"};   // the run file's order

using namespace tamfx;
static TickerData ticker_data(const std::string &sym) { return tamfx::ticker_data(FX, STAMP, TODAY, sym); }

// ---- file comparison
struct Cmp {
  bool bytes = false, shape = true;
  int fields = 0, equal = 0, same_number = 0, last_digit = 0, other = 0;
  std::string first, first_close;
};
static Cmp compare(const std::string &want_path, const std::string &got_path) {
  Cmp c;
  std::string w = text_of(want_path), g = text_of(got_path);
  c.bytes = !w.empty() && w == g;
  Rows a = hdata::csv_rows(w), b = hdata::csv_rows(g);
  if(a.size() != b.size() || a.empty() || a[0] != b[0]) {
    c.shape = false;
    c.first = "shape: " + std::to_string(a.size()) + " vs " + std::to_string(b.size()) + " lines";
    return c;
  }
  for(size_t i = 0; i < a.size(); i++) {
    if(a[i].size() != b[i].size()) {
      c.shape = false;
      c.first = "line " + std::to_string(i + 1) + " field count";
      return c;
    }
    for(size_t k = 0; k < a[i].size(); k++) {
      c.fields++;
      if(a[i][k] == b[i][k]) {
        c.equal++;
        continue;
      }
      double x, y;
      size_t dot = a[i][k].find('.');
      int dec = dot == std::string::npos ? 0 : static_cast<int>(a[i][k].size() - dot - 1);
      if(as_num(a[i][k], x) && as_num(b[i][k], y) && x == y) c.same_number++;   // "3.0" vs "3": the column's type
      else if(as_num(a[i][k], x) && as_num(b[i][k], y) && std::fabs(x - y) <= 1.0000001 * std::pow(10.0, -dec)) {
        c.last_digit++;
        if(c.first_close.empty()) c.first_close = "line " + std::to_string(i + 1) + " " + a[0][k] + ": " + a[i][k] + " vs " + b[i][k];
      }
      else {
        c.other++;
        if(c.first.empty()) c.first = "line " + std::to_string(i + 1) + " " + a[0][k] + ": " + a[i][k] + " vs " + b[i][k];
      }
    }
  }
  return c;
}
static void report(const std::string &what, const Cmp &c) {
  std::cout << "  " << what << ": " << (c.bytes ? "byte-equal" : "field-equal") << " " << c.equal << "/" << c.fields << " fields";
  if(c.same_number) std::cout << ", " << c.same_number << " the same number in another column type";
  if(c.last_digit) std::cout << ", " << c.last_digit << " differ in the last digit (first " << c.first_close << ")";
  if(c.other) std::cout << ", " << c.other << " differ (first " << c.first << ")";
  if(!c.shape) std::cout << " SHAPE " << c.first;
  std::cout << "\n";
}

TEST(tam_report_parity_with_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the inputs' pieces
TEST(tam_report_watchlists_and_extra_tickers) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_report_yahoo_contracts_are_yfinance_frames) {
  J rows = J::parse(R"([{"contractSymbol":"X261218C00010000","strike":10.0,"currency":"USD","lastPrice":1.5,"change":0.1,"percentChange":7.1,
    "volume":12,"openInterest":40,"bid":1.4,"ask":1.6,"contractSize":"REGULAR","expiration":1797552000,"lastTradeDate":1797282000,
    "impliedVolatility":0.5,"inTheMoney":true},
    {"contractSymbol":"X261218C00012500","strike":12.5,"currency":"USD","lastPrice":0.5,"change":0,"percentChange":0,
    "openInterest":3,"bid":0.4,"ask":0.6,"contractSize":"REGULAR","expiration":1797552000,"lastTradeDate":1797282000,
    "impliedVolatility":0.6,"inTheMoney":false}])");
  Raw r = yahoo_contracts(rows);
  CHECK_EQ(r.cols.size(), static_cast<size_t>(14));
  CHECK_EQ(r.cols[1], std::string("lastTradeDate"));
  CHECK_EQ(r.dtypes[r.ci("volume")], std::string("float64"));       // one contract has no volume
  CHECK_EQ(r.dtypes[r.ci("openInterest")], std::string("int64"));
  CHECK_EQ(r.dtypes[r.ci("inTheMoney")], std::string("bool"));
  CHECK_EQ(r.dtypes[r.ci("change")], std::string("float64"));
  CHECK_EQ(r.rows[0][1].get<std::string>(), std::string("2026-12-14 21:00:00+00:00"));
  CHECK(r.rows[1][static_cast<size_t>(r.ci("volume"))].is_null());
}

TEST(tam_report_finviz_profile_info) {
  std::vector<std::string> cols = {"Ticker", "Company", "Sector", "Industry", "Market Cap", "Shares Float", "Short Float", "Short Ratio", "Earnings Date"};
  std::string next;
  J info = profile_info_of(cols, {"AAPL", "Apple Inc", "Technology", "x", "1.0", "14514800000.0", "1.14%", "3.89", "1/29/2027 4:30:00 PM"}, TODAY, next);
  CHECK_EQ(next, std::string("2027-01-29"));
  CHECK(std::fabs(info["shortPercentOfFloat"]["v"].get<double>() - 0.0114) < 1e-12);
  CHECK_EQ(info["floatShares"]["v"].get<double>(), 14514800000.0);
  CHECK_EQ(info["shortRatio"]["v"].get<double>(), 3.89);
  CHECK(!info.contains("sharesShort"));   // the profile has no share count: Shares_Short stays blank
  profile_info_of(cols, {"AAPL", "", "", "", "", "", "", "", "11/2/2026 4:30:00 PM"}, TODAY, next);
  CHECK(next.empty());   // a past report is not the next one
}

TEST(tam_report_catalysts_from_the_news_store) {
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  std::vector<news::Item> items(3);
  items[0].id = "a";
  items[0].symbols = {"AAPL"};
  items[0].time = now - 3600;
  items[0].title = "Apple raises outlook";
  items[0].publisher = "Wire";
  items[1] = items[0];
  items[1].id = "b";
  items[1].time = now - 9 * 86400;   // too old
  items[2] = items[0];
  items[2].id = "c";
  items[2].symbols = {"MSFT"};
  Frame f = catalysts_of(items, "AAPL", "2027-01-29", now, 7);
  CHECK_EQ(f.rows.size(), static_cast<size_t>(2));
  CHECK_EQ(f.rows[0]["Type"].get<std::string>(), std::string("News"));
  CHECK_EQ(f.rows[0]["Tags"].get<std::string>(), std::string("Guidance"));
  CHECK_EQ(f.rows[0]["Timestamp"].get<std::string>(), std::string("2026-12-14 19:30:00"));
  CHECK_EQ(f.rows[1]["Detail"].get<std::string>(), std::string("Next earnings report 2027-01-29"));
  CHECK_EQ(f.rows[1]["Number"].get<long long>(), 2LL);
}

// A430: the analysts' grades and the ex-dividend date of a quoteSummary answer
TEST(tam_report_analyst_and_dividend_catalysts) {
  const Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30), noon = cal::from_et(cal::Date{2026, 12, 11}, 12 * 60);
  auto epoch = [](int m, int d) { return cal::days_from_civil(cal::Date{2026, m, d}) * 86400; };
  J grades = J::array();
  grades.push_back(J{{"epochGradeDate", noon}, {"firm", "Firm A"}, {"action", "up"}, {"fromGrade", "Hold"}, {"toGrade", "Buy"}});
  grades.push_back(J{{"epochGradeDate", noon - 3600}, {"firm", "Firm B"}, {"action", "init"}, {"fromGrade", ""}, {"toGrade", "Neutral"}});
  grades.push_back(J{{"epochGradeDate", now - 40 * 86400}, {"firm", "Firm C"}, {"action", "down"}, {"fromGrade", "Buy"}, {"toGrade", "Hold"}});
  J cal_ev = J{{"exDividendDate", epoch(12, 20)}, {"earnings", J{{"earningsDate", J::array({epoch(9, 1), epoch(12, 30), epoch(12, 28)})}}}};
  J doc;
  doc["quoteSummary"]["result"] = J::array();
  doc["quoteSummary"]["result"].push_back(J{{"upgradeDowngradeHistory", J{{"history", grades}}}, {"calendarEvents", cal_ev}});
  StockEvents ev;
  std::string why;
  CHECK(parse_events(doc.dump(), "2026-12-14", ev, why));
  CHECK_EQ(ev.ex_dividend, std::string("2026-12-20"));
  CHECK_EQ(ev.earnings, std::string("2026-12-28"));
  Frame f = catalysts_of({}, "AAPL", ev.earnings, now, 7, ev, 30);
  CHECK_EQ(f.rows.size(), static_cast<size_t>(4));   // Firm C is too old
  CHECK_EQ(f.rows[0]["Detail"].get<std::string>(), std::string("Firm B: init -> Neutral"));
  CHECK_EQ(f.rows[1]["Detail"].get<std::string>(), std::string("Firm A: up Hold -> Buy"));
  CHECK_EQ(f.rows[1]["Timestamp"].get<std::string>(), std::string("2026-12-11 12:00:00"));
  CHECK_EQ(f.rows[2]["Type"].get<std::string>(), std::string("Ex-dividend"));
  CHECK_EQ(public_catalysts(f).rows.size(), static_cast<size_t>(2));
  ev.ex_dividend = "2026-10-01";                     // more than 30 days ago
  CHECK_EQ(catalysts_of({}, "AAPL", "", now, 7, ev, 30).rows.size(), static_cast<size_t>(2));
  CHECK(parse_events(R"({"quoteSummary":{"result":[{}],"error":null}})", "2026-12-14", ev, why) && ev.grades.empty() && ev.ex_dividend.empty());
  CHECK(!parse_events("no", "2026-12-14", ev, why));
  CHECK(!parse_events(R"({"quoteSummary":{"result":null}})", "2026-12-14", ev, why));
}

// a fetcher that answers the bars from Alpaca and the options from Yahoo (OOA's files cannot answer)
class FakeFetcher : public news::Fetcher {
public:
  std::vector<std::string> asked;
  news::Response get(const news::Request &r) override {
    asked.push_back(r.source + " " + r.url);
    if(r.source == "alpaca_sip") {
      J bars = J::array();
      Ts t0 = cal::from_et(cal::Date{2026, 6, 1}, 0);
      for(int i = 0; i < 120; i++) {
        double p = 100 + i * 0.5;
        char b[32];
        cal::Date dd = cal::civil_from_days(cal::days_from_civil(cal::Date{2026, 6, 1}) + i);
        std::snprintf(b, sizeof b, "%04d-%02d-%02dT04:00:00Z", dd.y, dd.m, dd.d);
        bars.push_back(J{{"t", b}, {"o", p}, {"h", p + 1}, {"l", p - 1}, {"c", p + 0.25}, {"v", 1000000 + i}});
      }
      (void)t0;
      return {200, J{{"bars", J{{r.symbols.empty() ? std::string("TST") : r.symbols[0], bars}}}, {"next_page_token", nullptr}}.dump(), ""};
    }
    if(r.source == "yfinance_options") {
      J c = J{{"contractSymbol", "TST261218C00160000"}, {"strike", 160.0}, {"currency", "USD"}, {"lastPrice", 2.0}, {"change", 0.0},
              {"percentChange", 0.0}, {"volume", 900}, {"openInterest", 100}, {"bid", 1.9}, {"ask", 2.1}, {"contractSize", "REGULAR"},
              {"lastTradeDate", 1797282000}, {"impliedVolatility", 0.4}, {"inTheMoney", false}};
      J doc = {{"optionChain", {{"result", J::array({J{{"expirationDates", J::array({1797552000})}, {"options", J::array({J{{"calls", J::array({c})}, {"puts", J::array()}}})}}})},
                                {"error", nullptr}}}};
      return {200, doc.dump(), ""};
    }
    return {0, "", "no answer"};
  }
};

TEST(tam_report_run_through_the_chains) {
  std::string prod_root = osa_test::scratch("tam_run_prod_root"), out = osa_test::scratch("tam_run_out");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  auto chain = [&](const char *type, const char *svc) {
    data::ChainConfig c = pc.services[type];
    c.service = svc;
    return data::ProviderChain(c, prod_root);
  };
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  // while the old OSA owns the feeds nothing is asked
  {
    auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), f = chain("fundamentals", "fundamentals_tam_report");
    Chains ch{q, o, f};
    FakeFetcher ff;
    TamRunReport r = tam_report_run(ch, ff, TamRunConfig{}, out, prod_root, {"TST"}, now, nullptr);
    CHECK(r.held);
    CHECK(ff.asked.empty());
    CHECK(!fs::exists(out + "/all_stocks"));
  }
  put(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  put(out + "/var/stock_market_data/finvizelite_profile_stock_table_20261214_200001_" + std::to_string(now - 1800) + ".csv",
      "Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date\n"
      "TST,Test Co,Technology,Software,1000000000.0,50000000.0,20.00%,6.1,1/20/2027 8:00:00 AM\n");
  auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), f = chain("fundamentals", "fundamentals_tam_report");
  Chains ch{q, o, f};
  FakeFetcher ff;
  int resets = 0;
  TamRunConfig cfg;
  cfg.sleep = [](double) {};   // A231: alpaca_contracts (first) does not answer here; its retries do not wait
  TamRunReport r = tam_report_run(ch, ff, cfg, out, prod_root, {"TST"}, now, [&] { resets++; });
  CHECK(!r.held);
  CHECK_EQ(r.written, 1);
  CHECK(resets >= 1);
  CHECK_EQ(r.chains["quotes"].provider, std::string("alpaca_sip"));
  CHECK_EQ(r.chains["fundamentals"].provider, std::string("finviz_elite"));
  CHECK_EQ(r.chains["options"].provider, std::string("yfinance_options"));
  CHECK(r.chains["options"].level == data::Level::Fail);   // the paid alpaca_contracts and ooa_opra fell back: FAIL
  CHECK(!r.ok());
  Rows s = rows_of(out + "/all_stocks/TST/TST_summary_" + STAMP.substr(0, 9) + "203000.csv");
  CHECK(s.size() == 2);
  if(s.size() == 2) {
    CHECK_EQ(s[1][static_cast<size_t>(col(s, "Short_Percent_Of_Float"))], std::string("0.2"));
    CHECK_EQ(s[1][static_cast<size_t>(col(s, "Next_Earnings"))], std::string("2027-01-20"));
    CHECK_EQ(s[1][static_cast<size_t>(col(s, "Options_Expirations"))], std::string("2026-12-18"));
  }
  CHECK(fs::exists(out + "/all_stocks/TST/TST_options_20261214_203000.csv"));
  CHECK(fs::exists(out + "/all_stocks/summary_reports/all_stocks_summary.csv"));
  CHECK(fs::exists(prod_root + "/services/options_tam_report/status.json"));
  fs::remove_all(prod_root);
  fs::remove_all(out);
}

// ---- A231: the Alpaca option contracts (provider alpaca_contracts), on canned answers only
static std::string param_of(const news::Request &r, const std::string &k) {
  for(auto &p : r.params)
    if(p.first == k) return p.second;
  return "";
}
static J contract_of(const std::string &occ, const std::string &type, const std::string &exp, const std::string &strike, const std::string &oi) {
  return J{{"symbol", occ},     {"type", type},       {"expiration_date", exp}, {"strike_price", strike},
           {"open_interest", oi}, {"open_interest_date", "2026-12-11"}, {"status", "active"}, {"style", "american"}};
}
// four contracts within 45 days of 12/14 (two expirations) and one past it; three snapshots (one stale daily bar)
static J canned_contracts(int page) {
  if(page == 0)
    return J{{"option_contracts", J::array({contract_of("TST261218C00160000", "call", "2026-12-18", "160", "1200"),
                                             contract_of("TST261218P00150000", "put", "2026-12-18", "150", "800")})},
             {"next_page_token", "p2"}};
  return J{{"option_contracts", J::array({contract_of("TST270115C00170000", "call", "2027-01-15", "170", "300"),
                                           contract_of("TST261218C00017500", "call", "2026-12-18", "17.5", "0"),
                                           contract_of("TST270319C00200000", "call", "2027-03-19", "200", "5")})},
           {"next_page_token", nullptr}};
}
static J canned_snapshots(int page) {
  if(page == 0)
    return J{{"snapshots",
              J{{"TST261218C00160000",
                 J{{"latestQuote", J{{"bp", 2.1}, {"ap", 2.3}}},
                   {"latestTrade", J{{"p", 2.2}, {"t", "2026-12-14T20:59:00.000123Z"}}},
                   {"dailyBar", J{{"t", "2026-12-14T05:00:00Z"}, {"v", 1500}, {"c", 2.2}}},
                   {"prevDailyBar", J{{"c", 2.0}}},
                   {"impliedVolatility", 0.45}}}}},
             {"next_page_token", "s2"}};
  return J{{"snapshots",
            J{{"TST261218P00150000",
               J{{"latestQuote", J{{"bp", 0.9}, {"ap", 1.1}}}, {"dailyBar", J{{"t", "2026-12-11T05:00:00Z"}, {"v", 99}}}, {"impliedVolatility", 0.5}}},
              {"TST261218C00017500", J{{"latestQuote", J{{"bp", 13.5}, {"ap", 18.5}}}}}}},
           {"next_page_token", nullptr}};
}
// the canned Alpaca: contracts and snapshots in two pages each; hooks to answer otherwise
struct AlpacaScript {
  std::vector<news::Request> asked;
  std::vector<double> at;                                                    // the clock at each request
  std::function<bool(const news::Request &, news::Response &)> override_;   // true: answer this instead
  double *clock = nullptr;
  news::Response answer(const news::Request &r) {
    asked.push_back(r);
    at.push_back(clock ? *clock : 0);
    news::Response x;
    if(override_ && override_(r, x)) return x;
    std::string tok = param_of(r, "page_token");
    if(r.label.rfind("alpaca_contracts", 0) == 0) return {200, canned_contracts(tok.empty() ? 0 : 1).dump(), ""};
    if(r.label == "alpaca_option_snapshots") return {200, canned_snapshots(tok.empty() ? 0 : 1).dump(), ""};
    return {0, "", "unknown request"};
  }
};
class AlpacaFetcher : public FakeFetcher {
public:
  AlpacaScript script;
  int yahoo = 0;
  news::Response get(const news::Request &r) override {
    if(r.source == "alpaca_contracts") return script.answer(r);
    if(r.source == "yfinance_options") yahoo++;
    return FakeFetcher::get(r);
  }
};
static market::TamOptionsConfig opt_cfg() { return market::TamOptionsConfig{}; }

TEST(tam_alpaca_contract_row_merges_by_occ) {
  J snaps = canned_snapshots(0), more = canned_snapshots(1);
  for(auto &kv : more["snapshots"].items()) snaps["snapshots"][kv.key()] = kv.value();
  CHECK_EQ(snapshot_session(snaps["snapshots"]), std::string("2026-12-14"));
  J c1 = alpaca_contract_row(contract_of("TST261218C00160000", "call", "2026-12-18", "160", "1200"), snaps["snapshots"]["TST261218C00160000"],
                             "2026-12-14", 159.75);
  CHECK_EQ(c1["contractSymbol"].get<std::string>(), std::string("TST261218C00160000"));
  CHECK_EQ(c1["openInterest"].get<long long>(), 1200LL);   // the contract list's open interest (a string there)
  CHECK(c1["openInterest"].is_number_integer());
  CHECK_EQ(c1["strike"].get<double>(), 160.0);
  CHECK_EQ(c1["bid"].get<double>(), 2.1);
  CHECK_EQ(c1["volume"].get<double>(), 1500.0);
  CHECK(std::fabs(c1["change"].get<double>() - 0.2) < 1e-9);
  CHECK(std::fabs(c1["percentChange"].get<double>() - 10.0) < 1e-9);
  CHECK_EQ(c1["impliedVolatility"].get<double>(), 0.45);
  CHECK_EQ(c1["lastTradeDate"].get<long long>(), static_cast<long long>(cal::days_from_civil(cal::Date{2026, 12, 14})) * 86400 + 20 * 3600 + 59 * 60);
  CHECK(!c1["inTheMoney"].get<bool>());   // a 160 call, the stock at 159.75
  // a stale daily bar: no volume; no snapshot at all: the open interest only
  J p1 = alpaca_contract_row(contract_of("TST261218P00150000", "put", "2026-12-18", "150", "800"), snaps["snapshots"]["TST261218P00150000"], "2026-12-14", 159.75);
  CHECK(p1["volume"].is_null());
  CHECK(!p1["inTheMoney"].get<bool>());
  J c2 = alpaca_contract_row(contract_of("TST270115C00170000", "call", "2027-01-15", "170", "300"), J::object(), "2026-12-14", NAN);
  CHECK_EQ(c2["openInterest"].get<long long>(), 300LL);
  CHECK(c2["bid"].is_null() && c2["impliedVolatility"].is_null() && c2["lastTradeDate"].is_null());
  CHECK_EQ(c2["lastPrice"].get<double>(), 0.0);
  // the same frames as Yahoo's: the 14 option_chain columns, openInterest int64
  Raw r = yahoo_contracts(J::array({c1, c2}));
  CHECK_EQ(r.cols.size(), static_cast<size_t>(14));
  CHECK_EQ(r.dtypes[static_cast<size_t>(r.ci("openInterest"))], std::string("int64"));
  CHECK_EQ(r.dtypes[static_cast<size_t>(r.ci("volume"))], std::string("float64"));
  CHECK_EQ(r.rows[0][1].get<std::string>(), std::string("2026-12-14 20:59:00+00:00"));
}

TEST(tam_alpaca_pages_hosts_feeds_and_timeouts) {
  double clk = 1000;
  AlpacaFetcher f;
  f.script.clock = &clk;
  // a paper key: the live trading host answers 403, the paper host the list; no paid options feed: 403, then indicative
  f.script.override_ = [](const news::Request &r, news::Response &x) {
    if(r.label == "alpaca_contracts" || (r.label == "alpaca_option_snapshots" && param_of(r, "feed") == "opra")) {
      x = news::Response{403, "{\"message\": \"forbidden\"}", ""};
      return true;
    }
    return false;
  };
  AlpacaOptions a(f, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain c = a.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(c.outcome == AlpacaOptions::Outcome::Ok);
  CHECK(c.warning.empty());
  CHECK(c.expirations == std::vector<std::string>({"2026-12-18", "2027-01-15"}));   // 03/19 is past 45 days
  CHECK_EQ(c.contracts, static_cast<size_t>(4));
  CHECK_EQ(c.quoted, static_cast<size_t>(3));
  CHECK_EQ(c.oi_date, std::string("2026-12-11"));
  CHECK_EQ(c.chains.size(), static_cast<size_t>(2));
  if(c.chains.size() == 2) {
    CHECK_EQ(c.chains[0].first.rows.size(), static_cast<size_t>(2));   // 12/18 calls: 17.5, 160 (by strike)
    CHECK_EQ(c.chains[0].first.rows[0][0].get<std::string>(), std::string("TST261218C00017500"));
    CHECK_EQ(c.chains[0].second.rows.size(), static_cast<size_t>(1));
    CHECK_EQ(c.chains[1].first.rows.size(), static_cast<size_t>(1));
  }
  // contracts: live 403, paper page 1, paper page 2; snapshots: paid 403, indicative page 1, page 2
  const auto &q = f.script.asked;
  CHECK_EQ(q.size(), static_cast<size_t>(6));
  CHECK_EQ(a.requests(), 6);
  if(q.size() == 6) {
    CHECK_EQ(q[0].label, std::string("alpaca_contracts"));
    CHECK_EQ(q[1].label, std::string("alpaca_contracts_paper"));
    CHECK_EQ(param_of(q[1], "limit"), std::string("10000"));
    CHECK_EQ(param_of(q[1], "underlying_symbols"), std::string("TST"));
    CHECK_EQ(param_of(q[1], "status"), std::string("active"));
    CHECK_EQ(param_of(q[1], "expiration_date_gte"), std::string("2026-12-14"));
    CHECK_EQ(param_of(q[1], "expiration_date_lte"), std::string("2027-01-28"));
    CHECK(param_of(q[1], "page_token").empty());
    CHECK_EQ(param_of(q[2], "page_token"), std::string("p2"));
    CHECK_EQ(param_of(q[3], "feed"), std::string("opra"));
    CHECK_EQ(param_of(q[4], "feed"), std::string("indicative"));
    CHECK_EQ(param_of(q[4], "limit"), std::string("1000"));
    CHECK_EQ(param_of(q[4], "expiration_date_gte"), std::string("2026-12-18"));
    CHECK_EQ(param_of(q[4], "expiration_date_lte"), std::string("2027-01-15"));
    CHECK_EQ(param_of(q[5], "page_token"), std::string("s2"));
    for(auto &r : q) {
      CHECK_EQ(r.timeout_sec, 30);
      CHECK_EQ(r.connect_timeout_sec, 10);
      CHECK_EQ(r.key_record, std::string("market/alpaca"));   // the key store record: no key in the request
      for(auto &h : r.headers) CHECK(h.second.rfind("{key:", 0) == 0 || h.first == "Accept");
    }
  }
  // the pacing: 150 a minute, 0.4 s between two requests
  for(size_t i = 1; i < f.script.at.size(); i++) CHECK(f.script.at[i] - f.script.at[i - 1] >= 0.4 - 1e-9);
  // max_expirations 1: the nearest expiration only
  AlpacaFetcher g;
  AlpacaOptions b(g, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain one = b.fetch("TST", "2026-12-14", 45, 1, 159.75);
  CHECK(one.expirations == std::vector<std::string>({"2026-12-18"}));
  CHECK_EQ(one.contracts, static_cast<size_t>(3));
  // a page cap: the rest left out, said in the warning
  market::TamOptionsConfig capped = opt_cfg();
  capped.max_pages = 1;
  AlpacaFetcher h;
  AlpacaOptions pc(h, capped, 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain part = pc.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(part.outcome == AlpacaOptions::Outcome::Ok);
  CHECK_EQ(part.contracts, static_cast<size_t>(2));
  CHECK(part.warning.find("more than 1 pages of contracts") != std::string::npos);
}

TEST(tam_alpaca_429_waits_retry_after_then_backoff) {
  double clk = 1000;
  AlpacaFetcher f;
  f.script.clock = &clk;
  int contracts_429 = 0, snaps_429 = 0;
  f.script.override_ = [&](const news::Request &r, news::Response &x) {
    if(r.label == "alpaca_contracts" && contracts_429++ == 0) {
      x = news::Response{429, "{}", ""};
      x.retry_after = "7";
      return true;
    }
    if(r.label == "alpaca_option_snapshots" && snaps_429++ == 0) {
      x = news::Response{429, "{}", ""};   // no Retry-After: backoff_base_sec
      return true;
    }
    return false;
  };
  AlpacaOptions a(f, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain c = a.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(c.outcome == AlpacaOptions::Outcome::Ok);
  CHECK_EQ(c.quoted, static_cast<size_t>(3));
  CHECK_EQ(a.retries(), 2);
  CHECK_EQ(a.requests(), 6);   // 429, page 1, page 2; 429, page 1, page 2
  CHECK(a.waited() >= 7 + 5 - 1e-9);
  CHECK(f.script.at[1] - f.script.at[0] >= 7 - 1e-9);   // the contract list waited Retry-After
  CHECK(f.script.at[4] - f.script.at[3] >= 5 - 1e-9);   // the snapshots waited the backoff
  // a Retry-After past backoff_cap_sec: no wait, Alpaca stopped for the run (never a 10 minute sleep in the job)
  AlpacaFetcher g;
  g.script.override_ = [](const news::Request &, news::Response &x) {
    x = news::Response{429, "{}", ""};
    x.retry_after = "600";
    return true;
  };
  double before = clk;
  AlpacaOptions b(g, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain d = b.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(d.outcome == AlpacaOptions::Outcome::Failed);
  CHECK(b.down());
  CHECK(d.error.find("HTTP 429") != std::string::npos);
  CHECK_EQ(g.script.asked.size(), static_cast<size_t>(1));
  CHECK(clk - before < 1);
  // 429 after every retry: max_retries + 1 requests, then stopped
  AlpacaFetcher k;
  k.script.override_ = [](const news::Request &, news::Response &x) {
    x = news::Response{429, "{}", ""};
    return true;
  };
  AlpacaOptions e(k, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  CHECK(e.fetch("TST", "2026-12-14", 45, 6, 159.75).outcome == AlpacaOptions::Outcome::Failed);
  CHECK_EQ(k.script.asked.size(), static_cast<size_t>(1 + opt_cfg().max_retries));
  CHECK(e.waited() >= 5 + 10 + 20 - 1e-9);
}

TEST(tam_alpaca_timeout_deadline_and_symbols_not_served) {
  double clk = 1000;
  // a timeout (no answer): retried max_retries times, then Alpaca is stopped; the next ticker asks nothing
  AlpacaFetcher f;
  f.script.override_ = [](const news::Request &, news::Response &x) {
    x = news::Response{0, "", "no answer from alpaca_contracts: Timeout was reached"};
    return true;
  };
  AlpacaOptions a(f, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain c = a.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(c.outcome == AlpacaOptions::Outcome::Failed);
  CHECK(c.error.find("Timeout") != std::string::npos);
  CHECK(a.down());
  CHECK_EQ(f.script.asked.size(), static_cast<size_t>(1 + opt_cfg().max_retries));
  CHECK(a.fetch("TSU", "2026-12-14", 45, 6, 10).outcome == AlpacaOptions::Outcome::Failed);
  CHECK_EQ(f.script.asked.size(), static_cast<size_t>(1 + opt_cfg().max_retries));
  // past the job's deadline: no request is started
  AlpacaFetcher g;
  AlpacaOptions b(g, opt_cfg(), clk - 1, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain d = b.fetch("TST", "2026-12-14", 45, 6, 159.75);
  CHECK(d.outcome == AlpacaOptions::Outcome::Failed);
  CHECK(d.error.find("deadline") != std::string::npos);
  CHECK(g.script.asked.empty());
  // a backoff that would pass the deadline is not waited
  AlpacaFetcher h;
  h.script.override_ = [](const news::Request &, news::Response &x) {
    x = news::Response{503, "", ""};
    return true;
  };
  AlpacaOptions e(h, opt_cfg(), clk + 2, [&] { return clk; }, [&](double s) { clk += s; });
  CHECK(e.fetch("TST", "2026-12-14", 45, 6, 159.75).outcome == AlpacaOptions::Outcome::Failed);
  CHECK_EQ(h.script.asked.size(), static_cast<size_t>(1));
  // an underlying Alpaca does not list (422) or no Alpaca symbol: that ticker only, Alpaca stays up
  AlpacaFetcher k;
  k.script.override_ = [](const news::Request &r, news::Response &x) {
    if(param_of(r, "underlying_symbols") != "ODD") return false;
    x = news::Response{422, "{\"message\": \"invalid underlying\"}", ""};
    return true;
  };
  AlpacaOptions n(k, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  CHECK(n.fetch("ODD", "2026-12-14", 45, 6, 1).outcome == AlpacaOptions::Outcome::NotServed);
  CHECK(n.fetch("^VIX", "2026-12-14", 45, 6, 1).outcome == AlpacaOptions::Outcome::NotServed);
  CHECK(!n.down());
  CHECK_EQ(k.script.asked.size(), static_cast<size_t>(1));
  CHECK(n.fetch("BRK-B", "2026-12-14", 45, 6, 1).outcome == AlpacaOptions::Outcome::Ok);
  CHECK_EQ(param_of(k.script.asked[1], "underlying_symbols"), std::string("BRK.B"));
  // no contracts listed in the window: answered, no chain (no fallback to the backup for it)
  AlpacaFetcher m;
  m.script.override_ = [](const news::Request &r, news::Response &x) {
    if(r.label != "alpaca_contracts") return false;
    x = news::Response{200, "{\"option_contracts\": [], \"next_page_token\": null}", ""};
    return true;
  };
  AlpacaOptions e2(m, opt_cfg(), 0, [&] { return clk; }, [&](double s) { clk += s; });
  AlpacaOptions::Chain none = e2.fetch("TST", "2026-12-14", 45, 6, 1);
  CHECK(none.outcome == AlpacaOptions::Outcome::Ok);
  CHECK(none.expirations.empty());
  CHECK(none.warning.find("no listed option contracts") != std::string::npos);
  CHECK_EQ(m.script.asked.size(), static_cast<size_t>(1));   // no snapshot asked
}

// one run with the canned Alpaca: the old OSA options file (header, columns, openInterest col 12, the merged values,
// an atomic write), the chain on alpaca_contracts (PASS), and the public copies with no raw open interest
static void owner_osa(const std::string &prod_root, const std::string &out, Ts now) {
  put(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  put(out + "/var/stock_market_data/finvizelite_profile_stock_table_20261214_200001_" + std::to_string(now - 1800) + ".csv",
      "Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date\n"
      "TST,Test Co,Technology,Software,1000000000.0,50000000.0,20.00%,6.1,1/20/2027 8:00:00 AM\n");
}

TEST(tam_alpaca_run_writes_the_old_osa_options_file) {
  std::string prod_root = osa_test::scratch("tam_alp_prod_root"), out = osa_test::scratch("tam_alp_out");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  CHECK_EQ(pc.services["options"].chain.front().name, std::string("alpaca_contracts"));   // the paid primary
  CHECK_EQ(pc.services["options"].chain.back().name, std::string("yfinance_options"));    // the free backup
  auto chain = [&](const char *type, const char *svc) {
    data::ChainConfig c = pc.services[type];
    c.service = svc;
    return data::ProviderChain(c, prod_root);
  };
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  owner_osa(prod_root, out, now);
  auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), fu = chain("fundamentals", "fundamentals_tam_report");
  Chains ch{q, o, fu};
  AlpacaFetcher f;
  double clk = 1000;
  TamRunConfig cfg;
  cfg.clock = [&] { return clk; };
  cfg.sleep = [&](double s) { clk += s; };
  TamRunReport r = tam_report_run(ch, f, cfg, out, prod_root, {"TST"}, now, nullptr);
  CHECK_EQ(r.written, 1);
  CHECK_EQ(r.chains["options"].provider, std::string("alpaca_contracts"));
  CHECK(r.chains["options"].level == data::Level::Pass);
  CHECK(r.ok());
  CHECK_EQ(f.yahoo, 0);   // the backup not asked
  std::string dir = out + "/all_stocks/TST", path = dir + "/TST_options_20261214_203000.csv";
  Rows rows = rows_of(path);
  // the old OSA's header (its all_stocks/<T>/<T>_options_<stamp>.csv, the file OOA's open interest import reads)
  std::string head = text_of(path).substr(0, text_of(path).find('\n'));
  CHECK_EQ(head, std::string("Type,Expiration,contractSymbol,lastTradeDate,strike,lastPrice,bid,ask,change,percentChange,volume,openInterest,"
                             "impliedVolatility,inTheMoney,contractSize,currency,Unusual,Gamma,GEX"));
  CHECK_EQ(col(rows, "openInterest"), 11);   // column 12
  CHECK_EQ(rows.size(), static_cast<size_t>(5));   // the four contracts within 45 days
  std::map<std::string, std::vector<std::string>> by;
  for(size_t i = 1; i < rows.size(); i++) by[rows[i][2]] = rows[i];
  CHECK_EQ(by["TST261218C00160000"][11], std::string("1200"));
  CHECK_EQ(by["TST261218C00160000"][10], std::string("1500.0"));
  CHECK_EQ(by["TST261218C00160000"][12], std::string("0.45"));
  CHECK_EQ(by["TST261218P00150000"][11], std::string("800"));
  CHECK_EQ(by["TST270115C00170000"][11], std::string("300"));
  // a contract with a quote only: the same row as the old OSA wrote (12/18 BY file: no trade, no volume, no IV)
  std::string line;
  {
    std::string t = text_of(path);
    size_t p = t.find("Call,2026-12-18,TST261218C00017500,");
    if(p != std::string::npos) line = t.substr(p, t.find('\n', p) - p);
  }
  CHECK_EQ(line, std::string("Call,2026-12-18,TST261218C00017500,,17.5,0.0,13.5,18.5,0.0,0.0,0.0,0,0.0,True,REGULAR,USD,False,,0.0"));
  // the atomic write left no temporary file
  for(auto &e : fs::directory_iterator(dir)) CHECK(e.path().filename().string().front() != '.');
  // the full summary has the open interest; the public copies (A221, A224) do not
  Rows s = rows_of(dir + "/TST_summary_20261214_203000.csv");
  CHECK(s.size() == 2 && col(s, "Call_Open_Interest") >= 0);
  if(s.size() == 2 && col(s, "Call_Open_Interest") >= 0) CHECK(s[1][static_cast<size_t>(col(s, "Call_Open_Interest"))] != "0");
  std::string pub = text_of(out + "/all_stocks/summary_reports/all_stocks_summary_public.csv");
  CHECK(!pub.empty());
  for(const char *bad : {"Open_Interest", "OI_Ratio", "openInterest"}) CHECK(pub.find(bad) == std::string::npos);
  std::string page = text_of(dir + "/TST_public.inc.html");
  CHECK(!page.empty());
  std::string low = page;
  for(auto &ch2 : low) ch2 = static_cast<char>(std::tolower(static_cast<unsigned char>(ch2)));
  for(const char *bad : {"open interest", "openinterest", "open_interest"}) CHECK(low.find(bad) == std::string::npos);
  bool full_chart = false, public_chart = false;
  for(auto &e : fs::directory_iterator(dir)) {
    std::string n = e.path().filename().string();
    if(n.rfind("TST_gamma_public_", 0) == 0) public_chart = true;
    else if(n.rfind("TST_gamma_2", 0) == 0 && n.size() > 4 && n.substr(n.size() - 4) == ".png") full_chart = true;
  }
  CHECK(public_chart && full_chart);
  CHECK(page.find("TST_gamma_public_") != std::string::npos);
  CHECK(page.find("TST_gamma_2026") == std::string::npos);   // the public page shows only the derived chart
  bool logged = false;
  for(auto &l : r.log) logged = logged || l.rfind("alpaca_contracts: 1 of 1 tickers answered (cap 200)", 0) == 0;
  CHECK(logged);
  fs::remove_all(prod_root);
  fs::remove_all(out);
}

TEST(tam_alpaca_symbol_cap_and_fallback_to_yfinance) {
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  for(int round = 0; round < 2; round++) {
    std::string prod_root = osa_test::scratch("tam_cap_prod_root"), out = osa_test::scratch("tam_cap_out");
    auto chain = [&](const char *type, const char *svc) {
      data::ChainConfig c = pc.services[type];
      c.service = svc;
      return data::ProviderChain(c, prod_root);
    };
    owner_osa(prod_root, out, now);
    auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), fu = chain("fundamentals", "fundamentals_tam_report");
    Chains ch{q, o, fu};
    AlpacaFetcher f;
    double clk = 1000;
    TamRunConfig cfg;
    cfg.clock = [&] { return clk; };
    cfg.sleep = [&](double s) { clk += s; };
    if(round == 0) cfg.alpaca.max_symbols = 1;   // the cap: TST on Alpaca, TSU on the next provider
    else
      f.script.override_ = [](const news::Request &, news::Response &x) {   // Alpaca down: 500 after every retry
        x = news::Response{500, "", ""};
        return true;
      };
    TamRunReport r = tam_report_run(ch, f, cfg, out, prod_root, {"TST", "TSU"}, now, nullptr);
    CHECK_EQ(r.written, 2);
    if(round == 0) {
      CHECK_EQ(r.chains["options"].provider, std::string("alpaca_contracts"));   // the cap is no failure
      CHECK(r.chains["options"].level == data::Level::Pass);
      CHECK_EQ(f.yahoo, 1);   // TSU only
      for(auto &a : f.script.asked) CHECK_EQ(param_of(a, "underlying_symbols").empty() ? std::string("TST") : param_of(a, "underlying_symbols"), std::string("TST"));
      bool capped = false;
      for(auto &l : r.log) capped = capped || l == "WARNING: alpaca_contracts symbol cap 1 reached: 1 tickers left to the next provider";
      CHECK(capped);
    } else {
      CHECK_EQ(r.chains["options"].provider, std::string("yfinance_options"));
      CHECK(r.chains["options"].level == data::Level::Fail);   // a paid provider fell back: FAIL, alerted
      CHECK(!r.ok());
      CHECK_EQ(f.yahoo, 2);
      CHECK_EQ(f.script.asked.size(), static_cast<size_t>(1 + cfg.alpaca.max_retries));   // stopped after TST
      bool down = false;
      for(auto &l : r.log) down = down || l.rfind("WARNING: alpaca_contracts stopped for this run: alpaca_contracts TST: HTTP 500", 0) == 0;
      CHECK(down);
      osa::J st;
      CHECK(osa::read_json(prod_root + "/services/options_tam_report/status.json", st));
      CHECK_EQ(st.value("primary", ""), std::string("alpaca_contracts"));
      CHECK(st.value("paid_fallback", false));
    }
    fs::remove_all(prod_root);
    fs::remove_all(out);
  }
}

// the typed settings of etc/market.json "tam_options": the repo's file loads, a bad value is refused
TEST(tam_alpaca_settings_are_typed) {
  market::MarketConfig mc;
  std::string why;
  osa::J file;
  CHECK(osa::read_json(std::string(OSA_BUILD_REPO) + "/etc/market.json", file));
  CHECK(market::parse_config(file, mc, why));
  CHECK_EQ(mc.tam_options.max_symbols, 200);
  CHECK_EQ(mc.tam_options.rate_per_min, 150);
  CHECK_EQ(mc.tam_options.snapshot_feed, std::string("paid"));
  for(const char *bad : {R"({"tam_options": {"max_symbols": 0}})", R"({"tam_options": {"rate_per_min": 500}})",
                         R"({"tam_options": {"snapshot_feed": "sip"}})", R"({"tam_options": {"api_key": "x"}})",
                         R"({"tam_options": {"backoff_base_sec": 60, "backoff_cap_sec": 30}})", R"({"tam_options": {"unknown": 1}})"}) {
    market::MarketConfig m2;
    std::string w2;
    CHECK(!market::parse_config(osa::J::parse(bad), m2, w2));
    CHECK(!w2.empty());
  }
}

// ---- A234: OSA's own implied volatility where Alpaca's snapshot has none
TEST(tam_iv_black_scholes_round_trip) {
  // the textbook values: S 100, K 100, a year, r 5 %, vol 20 %
  CHECK(std::fabs(bs_price(100, 100, 1, 0.2, 0.05, true) - 10.4506) < 1e-4);
  CHECK(std::fabs(bs_price(100, 100, 1, 0.2, 0.05, false) - 5.5735) < 1e-4);
  int solved = 0;
  for(bool call : {true, false})
    for(double k : {60.0, 80.0, 95.0, 100.0, 105.0, 120.0, 150.0})
      for(double days : {1.0, 2.0, 7.0, 30.0, 180.0})
        for(double vol : {0.05, 0.2, 0.6, 1.5, 4.0}) {
          double t = days / 365, price = bs_price(100, k, t, vol, 0.04, call);
          // put-call parity of the pricer itself
          if(call) CHECK(std::fabs(price - bs_price(100, k, t, vol, 0.04, false) - (100 - k * std::exp(-0.04 * t))) < 1e-9);
          double iv = implied_vol(price, 100, k, t, 0.04, call);
          double vega = (bs_price(100, k, t, vol + 1e-4, 0.04, call) - bs_price(100, k, t, vol - 1e-4, 0.04, call)) / 2e-4;
          if(vega < 1e-3 || price < 1e-6) continue;   // a price that does not move with the volatility (deep ITM / OTM at expiry)
          CHECK(std::isfinite(iv));
          if(std::isfinite(iv)) {
            CHECK(std::fabs(iv - vol) < 1e-5);
            CHECK(std::fabs(bs_price(100, k, t, iv, 0.04, call) - price) < 1e-6);
            solved++;
          }
        }
  CHECK(solved > 100);   // 118 of the 350 cases move with the volatility enough to solve
  // near expiry at the money (a day, the floor the gamma uses), and a penny stock
  CHECK(std::fabs(implied_vol(bs_price(0.6, 0.5, 1.0 / 365, 2.5, 0.04, true), 0.6, 0.5, 1.0 / 365, 0.04, true) - 2.5) < 1e-5);
  // no solution: under the intrinsic value, over the spot (a call) / the discounted strike (a put), nothing to solve
  CHECK(std::isnan(implied_vol(15, 100, 80, 30.0 / 365, 0.04, true)));       // intrinsic 20
  CHECK(std::isnan(implied_vol(3, 100, 120, 30.0 / 365, 0.04, false)));      // intrinsic 20
  CHECK(std::isnan(implied_vol(101, 100, 100, 30.0 / 365, 0.04, true)));     // a call worth more than the stock
  CHECK(std::isnan(implied_vol(0, 100, 100, 30.0 / 365, 0.04, true)));
  CHECK(std::isnan(implied_vol(2, NAN, 100, 30.0 / 365, 0.04, true)));
  CHECK(std::isnan(implied_vol(2, 100, 0, 30.0 / 365, 0.04, true)));
  CHECK(std::isnan(implied_vol(1e-9, 100, 100, 30.0 / 365, 0.04, true)));   // under the kIvMin price
  // the years as the gamma counts them
  CHECK_EQ(option_years("2026-12-22", "2026-12-24"), 2.0 / 365);
  CHECK_EQ(option_years("2026-12-22", "2026-12-22"), 1.0 / 365);
  CHECK_EQ(option_years("2026-12-22", "2026-12-18"), 1.0 / 365);
  CHECK_EQ(option_years("2026-12-22", "2027-01-15"), 24.0 / 365);
}

TEST(tam_iv_osa_fill_of_a_contract_row) {
  auto row_of = [](const J &snap, const std::string &occ, const std::string &type, const std::string &strike) {
    J c = contract_of(occ, type, "2027-01-15", strike, "100");
    J r = alpaca_contract_row(c, snap, "2026-12-22", 584.17);
    return std::make_pair(c, r);
  };
  // quoted, no IV: the mid's IV (BRK-B, 12/22: bid / ask, impliedVolatility absent)
  auto a = row_of(J{{"latestQuote", J{{"bp", 9.4}, {"ap", 10.2}}}}, "BRKB270115C00590000", "call", "590");
  CHECK(a.second["impliedVolatility"].is_null());
  CHECK(osa_implied_vol(a.second, a.first, "2026-12-22", 584.17, 0.04));
  double iv = a.second["impliedVolatility"].get<double>();
  CHECK(iv > 0.1 && iv < 0.5);
  CHECK_EQ(iv, std::round(iv * 10000) / 10000);   // 4 places, as Alpaca's
  CHECK(std::fabs(bs_price(584.17, 590, 24.0 / 365, iv, 0.04, true) - 9.8) < 0.01);
  // an IV of 0 is none too; a put on the last trade when the quote is one sided
  auto b = row_of(J{{"latestQuote", J{{"bp", 0.0}, {"ap", 12.0}}}, {"latestTrade", J{{"p", 6.5}, {"t", "2026-12-22T15:00:00Z"}}}, {"impliedVolatility", 0}},
                  "BRKB270115P00580000", "put", "580");
  CHECK(osa_implied_vol(b.second, b.first, "2026-12-22", 584.17, 0.04));
  CHECK(std::fabs(bs_price(584.17, 580, 24.0 / 365, b.second["impliedVolatility"].get<double>(), 0.04, false) - 6.5) < 0.01);
  // Alpaca's own IV is kept
  auto c = row_of(J{{"latestQuote", J{{"bp", 9.4}, {"ap", 10.2}}}, {"impliedVolatility", 0.33}}, "BRKB270115C00590000", "call", "590");
  CHECK(!osa_implied_vol(c.second, c.first, "2026-12-22", 584.17, 0.04));
  CHECK_EQ(c.second["impliedVolatility"].get<double>(), 0.33);
  // no usable price (a one sided quote, no trade), no solution (under intrinsic), no spot: left blank
  auto d = row_of(J{{"latestQuote", J{{"bp", 0.0}, {"ap", 0.05}}}}, "BRKB270115C00700000", "call", "700");
  CHECK(!osa_implied_vol(d.second, d.first, "2026-12-22", 584.17, 0.04));
  CHECK(d.second["impliedVolatility"].is_null());
  auto e = row_of(J{{"latestQuote", J{{"bp", 280.0}, {"ap", 282.0}}}}, "BRKB270115C00290000", "call", "290");   // intrinsic 294
  CHECK(!osa_implied_vol(e.second, e.first, "2026-12-22", 584.17, 0.04));
  CHECK(e.second["impliedVolatility"].is_null());
  auto g = row_of(J{{"latestQuote", J{{"bp", 9.4}, {"ap", 10.2}}}}, "BRKB270115C00590000", "call", "590");
  CHECK(!osa_implied_vol(g.second, g.first, "2026-12-22", NAN, 0.04));
  // an adjusted series (root BLNK1, BLNK 12/22) or a contract size other than 100: not 100 shares, no IV computed
  auto h = row_of(J{{"latestQuote", J{{"bp", 0.04}, {"ap", 0.05}}}}, "BLNK1270115C00005000", "call", "5");
  CHECK(!osa_implied_vol(h.second, h.first, "2026-12-22", 5.44, 0.04));
  auto k = row_of(J{{"latestQuote", J{{"bp", 0.8}, {"ap", 1.0}}}}, "TST270115C00005000", "call", "5");
  k.first["size"] = "10";
  CHECK(!osa_implied_vol(k.second, k.first, "2026-12-22", 5.44, 0.04));
  k.first["size"] = "100";
  CHECK(osa_implied_vol(k.second, k.first, "2026-12-22", 5.44, 0.04));
}

// the symbol sent to Alpaca for a class share: the old OSA's alpaca_symbol (osa_fetch/alpaca_bars.h), dash to dot, for
// the contract list's underlying_symbols and the snapshots' path alike; the OCC root (BRKB) comes back in the contract
// symbols and the merge is by that symbol, so it needs no mapping (12/22: BRK-B 980 contracts, 980 quoted)
TEST(tam_alpaca_class_share_symbol) {
  namespace msrc = osa::market::sources;
  CHECK_EQ(msrc::alpaca_underlying("BRK-B"), std::string("BRK.B"));
  CHECK_EQ(msrc::alpaca_underlying("brk-b"), std::string("BRK.B"));
  CHECK_EQ(msrc::alpaca_underlying("BRK.B"), std::string("BRK.B"));
  CHECK_EQ(msrc::alpaca_underlying("BF-A"), std::string("BF.A"));
  CHECK_EQ(msrc::alpaca_underlying("AAPL"), std::string("AAPL"));
  CHECK(msrc::alpaca_underlying("SHOP.TO").empty());   // a foreign listing
  CHECK(msrc::alpaca_underlying("^VIX").empty());
  CHECK(msrc::alpaca_underlying("ES=F").empty());
  CHECK(msrc::alpaca_underlying("A-B-C").empty());
  news::Request q = msrc::option_contracts_request(0, msrc::alpaca_underlying("BRK-B"), "2026-12-22", "2027-02-05", 10000, "");
  CHECK_EQ(param_of(q, "underlying_symbols"), std::string("BRK.B"));
  news::Request s = msrc::option_snapshots_request(msrc::alpaca_underlying("BRK-B"), "paid", "2026-12-24", "2027-01-29", 1000, "");
  CHECK(s.url.size() > 6 && s.url.substr(s.url.size() - 6) == "/BRK.B");
}

// a BRK-B chain as Alpaca answered 12/22 (quotes and open interest, no implied volatility on any contract): the run
// computes the IV, so the options file has Gamma / GEX and the gamma by strike is not flat; the public copies still
// carry no raw open interest or implied volatility column
TEST(tam_alpaca_quotes_without_iv_get_gamma) {
  std::string prod_root = osa_test::scratch("tam_iv_prod_root"), out = osa_test::scratch("tam_iv_out");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  auto chain = [&](const char *type, const char *svc) {
    data::ChainConfig c = pc.services[type];
    c.service = svc;
    return data::ProviderChain(c, prod_root);
  };
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  owner_osa(prod_root, out, now);
  auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), fu = chain("fundamentals", "fundamentals_tam_report");
  Chains ch{q, o, fu};
  AlpacaFetcher f;
  // the fake bars close at 159.75; strikes 150..170 of 12/18 and 1/15, each with a two sided quote and no IV
  f.script.override_ = [](const news::Request &r, news::Response &x) {
    J cs = J::array(), sn = J::object();
    for(const char *exp : {"2026-12-18", "2027-01-15"})
      for(int k = 150; k <= 170; k += 5)
        for(const char *type : {"call", "put"}) {
          char occ[40];
          std::snprintf(occ, sizeof occ, "BRKB%s%c%08d", std::string(exp).substr(2).erase(2, 1).erase(4, 1).c_str(), type[0] == 'c' ? 'C' : 'P', k * 1000);
          cs.push_back(contract_of(occ, type, exp, std::to_string(k), std::to_string(100 + k)));
          double t = option_years("2026-12-14", exp), mid = bs_price(159.75, k, t, 0.3, 0.04, type[0] == 'c');
          sn[occ] = J{{"latestQuote", J{{"bp", mid * 0.98}, {"ap", mid * 1.02}}}};   // the mid is the price at 30 %
        }
    if(r.label.rfind("alpaca_contracts", 0) == 0) {
      if(param_of(r, "underlying_symbols") != "BRK.B") return false;
      x = news::Response{200, J{{"option_contracts", cs}, {"next_page_token", nullptr}}.dump(), ""};
      return true;
    }
    if(r.label == "alpaca_option_snapshots") {
      if(r.url.find("/snapshots/BRK.B") == std::string::npos) return false;
      x = news::Response{200, J{{"snapshots", sn}, {"next_page_token", nullptr}}.dump(), ""};
      return true;
    }
    return false;
  };
  double clk = 1000;
  TamRunConfig cfg;
  cfg.clock = [&] { return clk; };
  cfg.sleep = [&](double s) { clk += s; };
  TamRunReport r = tam_report_run(ch, f, cfg, out, prod_root, {"BRK-B"}, now, nullptr);
  CHECK_EQ(r.written, 1);
  CHECK_EQ(r.chains["options"].provider, std::string("alpaca_contracts"));
  std::string dir = out + "/all_stocks/BRK-B";
  Rows rows = rows_of(dir + "/BRK-B_options_20261214_203000.csv");
  CHECK_EQ(rows.size(), static_cast<size_t>(21));
  int ivc = col(rows, "impliedVolatility"), gc = col(rows, "Gamma"), xc = col(rows, "GEX");
  CHECK(ivc == 12 && gc >= 0 && xc >= 0);
  int with_gex = 0;
  for(size_t i = 1; i < rows.size() && ivc >= 0 && gc >= 0 && xc >= 0; i++) {
    double iv = std::stod(rows[i][static_cast<size_t>(ivc)]);
    CHECK(std::fabs(iv - 0.3) < 1e-3);   // the volatility the quotes were priced at (4 places)
    CHECK(!rows[i][static_cast<size_t>(gc)].empty() && std::stod(rows[i][static_cast<size_t>(gc)]) > 0);
    if(std::fabs(std::stod(rows[i][static_cast<size_t>(xc)])) > 0) with_gex++;
  }
  CHECK_EQ(with_gex, 20);
  Rows g;
  for(auto &e : fs::directory_iterator(dir))
    if(e.path().filename().string().rfind("BRK-B_gamma_by_strike_", 0) == 0) g = rows_of(e.path().string());
  CHECK(g.size() > 1);
  bool nonflat = false;
  for(size_t i = 1; i < g.size(); i++)
    for(size_t k = 1; k < g[i].size(); k++) nonflat = nonflat || (!g[i][k].empty() && std::stod(g[i][k]) != 0);
  CHECK(nonflat);
  bool logged = false, total = false;
  for(auto &l : r.log) {
    logged = logged || l == "INFO BRK-B: alpaca_contracts: 20 contracts (20 quoted), open interest of 2026-12-11, IV computed by OSA for 20 contracts "
                            "(none from Alpaca)";
    total = total || (l.rfind("alpaca_contracts: 1 of 1 tickers answered", 0) == 0 && l.find("IV computed by OSA for 20 contracts") != std::string::npos);
  }
  CHECK(logged && total);
  // the public copies (A221 page and gamma chart, A224 summary): no raw open interest or implied volatility column
  std::string pub = text_of(out + "/all_stocks/summary_reports/all_stocks_summary_public.csv");
  CHECK(!pub.empty());
  for(const char *bad : {"Open_Interest", "OI_Ratio", "openInterest", "impliedVolatility"}) CHECK(pub.find(bad) == std::string::npos);
  std::string page = text_of(dir + "/BRK-B_public.inc.html"), low = page;
  CHECK(!page.empty());
  for(auto &c2 : low) c2 = static_cast<char>(std::tolower(static_cast<unsigned char>(c2)));
  for(const char *bad : {"open interest", "openinterest", "open_interest", "impliedvolatility"}) CHECK(low.find(bad) == std::string::npos);
  CHECK(page.find("BRK-B_gamma_public_") != std::string::npos);
  fs::remove_all(prod_root);
  fs::remove_all(out);
}

// A215: OOA's data root of a run: --ooa-data, else $OSA_OOA_DATA, else $HOME/ooa_data (a job of a manager started
// without the variable said "OOA's data root is not set")
TEST(a437_the_websites_tam_date_moves_with_a_whole_run) {
  fs::path d = fs::temp_directory_path() / ("a437_" + std::to_string(::getpid()));
  fs::create_directories(d / "all_stocks");
  const std::string file = (d / "all_stocks/osa_tam_last_update.txt").string();
  put(file, "1797646390\n");   // the old OSA's last one, 12/18
  TamRunReport r;
  r.tickers = 10;
  CHECK_EQ(stamp_tam_update(d.string(), r, true, 1798013102), std::string());   // nothing written: the old date stands
  r.written = 9;
  CHECK_EQ(stamp_tam_update(d.string(), r, false, 1798013102), std::string());   // --symbols
  CHECK_EQ(text_of(file), std::string("1797646390\n"));
  r.chains["options"].level = data::Level::Fail;   // on the backup: the data is new all the same
  CHECK_EQ(stamp_tam_update(d.string(), r, true, 1798013102), std::string("all_stocks/osa_tam_last_update.txt"));
  CHECK_EQ(text_of(file), std::string("1798013102\n"));
  fs::remove_all(d);
}

// The command itself (`osa_services market replay tam-report`), on the answers a run of the library got: a whole run moves
// the website's TAM date and writes the watch list pages (A431), a run with --symbols does neither. The first A437
// tested only the function, and the command never called it.
class KeepingFetcher : public news::Fetcher {
public:
  FakeFetcher from;
  std::string dir;
  int n = 0;
  std::string index;
  news::Response get(const news::Request &r) override {
    news::Response a = from.get(r);
    if(a.status == 200) {
      std::string f = "a" + std::to_string(n++) + ".json";
      put(dir + "/" + f, a.body);
      index += f + "\t" + news::full_url(r) + "\n";
    }
    return a;
  }
};

TEST(a437_the_command_moves_the_tam_date_and_writes_the_pages) {
  std::string prod_root = osa_test::scratch("tam_cmd_prod_root"), rec = osa_test::scratch("tam_cmd_rec");
  Ts now = cal::from_et(cal::Date{2026, 12, 14}, 20 * 60 + 30);
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  auto chain = [&](const char *type, const char *svc) {
    data::ChainConfig c = pc.services[type];
    c.service = svc;
    return data::ProviderChain(c, prod_root);
  };
  std::string lib = osa_test::scratch("tam_cmd_lib");
  owner_osa(prod_root, lib, now);
  auto q = chain("quotes", "quotes_tam_report"), o = chain("options", "options_tam_report"), fu = chain("fundamentals", "fundamentals_tam_report");
  Chains ch{q, o, fu};
  KeepingFetcher k;
  k.dir = rec;
  TamRunConfig cfg;
  cfg.sleep = [](double) {};
  CHECK_EQ(tam_report_run(ch, k, cfg, lib, prod_root, {"TST"}, now, nullptr).written, 1);
  put(rec + "/index.tsv", k.index);
  for(bool whole : {true, false}) {
    std::string out = osa_test::scratch(whole ? "tam_cmd_whole" : "tam_cmd_symbols");
    owner_osa(prod_root, out, now);
    put(out + "/all_stocks/osa_tam_last_update.txt", "1797646390\n");
    put(out + "/profiles/owner/watchlists/mine.txt", "TST\n");
    std::string cmd = "OSA_PROD_DATA='" + prod_root + "' OSA_DATA= HOME='" + prod_root + "' '" OSA_SERVICES_BIN "' market replay tam-report --recorded '" + rec +
                      "' --now " + std::to_string(now) + " --out '" + out + "'" + (whole ? "" : " --symbols TST") + " > '" + out + "/said.txt' 2>&1";
    int rc = std::system(cmd.c_str());
    (void)rc;   // 1 here: the options come from the backup
    if(text_of(out + "/said.txt").find("\"written\": 1") == std::string::npos) std::cerr << text_of(out + "/said.txt") << "\n";
    CHECK(text_of(out + "/said.txt").find("\"written\": 1") != std::string::npos);
    CHECK_EQ(text_of(out + "/all_stocks/osa_tam_last_update.txt"), whole ? std::to_string(now) + "\n" : std::string("1797646390\n"));
    int pages = 0;
    for(auto &e : fs::recursive_directory_iterator(out + "/profiles"))
      if(e.path().extension() == ".html") pages++;
    CHECK_EQ(pages > 0, whole);
  }
}

TEST(tam_report_ooa_data_root_default) {
  CHECK_EQ(ooa_data_root("/given", "/env", "/u"), std::string("/given"));
  CHECK_EQ(ooa_data_root("", "/env", "/u"), std::string("/env"));
  CHECK_EQ(ooa_data_root("", "", "/u"), std::string("/u/ooa_data"));
  CHECK_EQ(ooa_data_root("", "", ""), std::string());
}

TEST_MAIN()
