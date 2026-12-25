// SPDX-License-Identifier: GPL-3.0-or-later
// test_sip_pages.cpp: the SIP site pages (cpp/src/data/sip/sip_pages.h, sip_html.h; docs/sip_pages.md), the fragments
// the website's /stocks/sip/ page includes.
//
// Fixtures (the old OSA's own files, copied read only; public files only):
//   sip_pages_2026-12-15/published   the old OSA's published lists of 12/15 (and 12/14 20:00 for after hours): the four
//                                    session top 10 lists (pre 09:24:25, regular 10:45:04, post 20:00:01, overnight
//                                    03:30:11) and the three gainers lists
//   sip_pages_2026-12-15/expected    the old OSA's fragments of those same runs, byte for byte
//   sip_pages_2026-12-15/report.tar.xz   the 10:45:04 run's day list, sip_candidates.csv, archived universe, recorded
//                                    market regime and the old OSA's sip_report.inc.html
//   sip_pages_2026-12-15/tam_reports.txt  the tickers that had an OSA TAM page then (their card / table links)
//   sip_plan_2026-12-14_private_rules/pages.tar.xz   the old OSA's pages of that recorded run (the run-path parity)
// The summary timelines (sip_timelines.h) are checked for their size, rows, series and levels against the old OSA's
// charts of the same runs (PNG sizes below, from its archive/charts copies); their pixels are not compared.
#include <algorithm>
#include <cmath>
#include <chrono>
#include <ctime>
#include <filesystem>
#include <regex>
#include <fstream>
#include <sstream>

#include "json_io.h"
#include "sip_confidence.h"
#include "sip_derived.h"
#include "sip_html.h"
#include "sip_outputs.h"
#include "sip_pages.h"
#include "sip_run.h"
#include "sip_timelines.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;
using namespace osa::sip::pages;

namespace {

const std::string FX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/sip_pages_2026-12-15";

std::string text_of(const std::string &path) {
  std::ifstream f(path, std::ios::binary);
  std::ostringstream s;
  s << f.rdbuf();
  return s.str();
}
std::string stamp(const char *key) {
  J s = J::parse(text_of(FX + "/stamps.json"));
  return s[key].get<std::string>();
}
// a data root with an (empty) OSA TAM page for each ticker that had one, so the cards link as the old OSA's did
std::string tam_root(const std::string &tmp) {
  std::istringstream in(text_of(FX + "/tam_reports.txt"));
  std::string t;
  while(std::getline(in, t)) {
    if(t.empty()) continue;
    fs::create_directories(tmp + "/all_stocks/" + t);
    std::ofstream(tmp + "/all_stocks/" + t + "/" + t + ".html") << "";
  }
  return tmp;
}
// the first line where a and b differ (a failed byte-equal test says where)
std::string first_diff(const std::string &a, const std::string &b) {
  size_t i = 0;
  while(i < a.size() && i < b.size() && a[i] == b[i]) i++;
  if(i == a.size() && i == b.size()) return "";
  size_t s = i > 120 ? i - 120 : 0;
  return "at byte " + std::to_string(i) + ":\n  the old OSA: " + a.substr(s, 240) + "\n  osa_prod:       " + b.substr(s, 240);
}
#define CHECK_BYTES(want, got)                                         \
  do {                                                                 \
    std::string d_ = first_diff(want, got);                            \
    if(!d_.empty()) std::cout << "  " << d_ << "\n";                   \
    CHECK(d_.empty());                                                 \
  } while(0)

// A page rendered from a PUBLISHED list against the old OSA's page of the same run. The published CSV files carry every
// number rounded to 4 decimals (pandas round(4)), the old OSA's page was rendered from the run's full values, so two
// things can differ and nothing else: a sort key (data-v="...", never shown) and, where the rounded value sits on a
// 0.05% boundary, the last digit of a shown percent (+24.5% from 0.245496 vs +24.6% from 0.2455). Every other byte
// must be equal; the run's own pages (run_pages_match_old_osa_for_a_recorded_run) are byte-equal, percents included.
struct Rounding { int keys = 0, pcts = 0; };
Rounding same_but_rounding(const std::string &want, const std::string &got, bool &ok) {
  static const std::regex tok("data-v=\"[^\"]*\"|[+-]?[0-9][0-9,]*\\.[0-9]+%");
  auto norm = [](const std::string &s, std::vector<std::string> &toks) {
    std::string out;
    size_t last = 0;
    for(std::sregex_iterator it(s.begin(), s.end(), tok), e; it != e; ++it) {
      out += s.substr(last, (size_t)it->position() - last) + "\x01";
      toks.push_back(it->str());
      last = (size_t)(it->position() + it->length());
    }
    return out + s.substr(last);
  };
  // the up / down colour of a percent goes with its sign: a value that rounds to zero in the CSV loses it
  // (the old OSA: <span class="osa-down">-0.0%</span> from -0.00045, the CSV -0.0005: -0.1%); the value is compared below
  static const std::regex zero("<span class=\"osa-(?:up|down)\">([+-]?[0-9][0-9,]*\\.[0-9]+%)</span>");
  std::vector<std::string> a, b;
  std::string na = norm(std::regex_replace(want, zero, "$1"), a), nb = norm(std::regex_replace(got, zero, "$1"), b);
  Rounding r;
  std::string d = first_diff(na, nb);
  ok = d.empty() && a.size() == b.size();
  if(!d.empty()) std::cout << "  " << d << "\n";
  for(size_t i = 0; ok && i < a.size(); i++) {
    if(a[i] == b[i]) continue;
    if(a[i].rfind("data-v=", 0) == 0) {
      double x = std::atof(a[i].c_str() + 8), y = std::atof(b[i].c_str() + 8);
      if(b[i].rfind("data-v=", 0) == 0 && std::fabs(x - y) <= 5.0001e-5 * std::max(1.0, std::fabs(x))) { r.keys++; continue; }
    } else {
      auto pc = [](std::string t) { t.erase(std::remove(t.begin(), t.end(), ','), t.end()); return std::atof(t.c_str()); };
      if(std::fabs(pc(a[i]) - pc(b[i])) <= 0.1 + 1e-9) { r.pcts++; std::cout << "  rounding: the old OSA " << a[i] << ", from the CSV " << b[i] << "\n"; continue; }
    }
    std::cout << "  differs: the old OSA " << a[i] << ", osa_prod " << b[i] << "\n";
    ok = false;
  }
  return r;
}
#define CHECK_PAGE(want, got)                                          \
  do {                                                                 \
    bool ok_ = false;                                                  \
    same_but_rounding(want, got, ok_);                                 \
    CHECK(ok_);                                                        \
  } while(0)

// The one-entry form of a page is the old OSA's page with exactly the one-entry items taken out (D20): the "Add (cost
// remediation)" price, the "Risk from blended cost" line, the "Entry: ..." line and the entry styles in the list's
// intro. Rows: the same rows (single_entry applied) for both, so the layout is the only difference here; what
// single_entry changes in a row (the entry state and the exit rules) is checked by one_entry_rows_rewrite_only_the_add.
std::string drop_one_entry_items(std::string legacy) {
  static const std::regex add("\n<span title=\"A deeper dip to add a chunk into[^\n]*Add \\(cost remediation\\)</span><b>[^<]*</b>");
  static const std::regex risk("\n<span>Risk from blended cost [^<]*</span>");
  static const std::regex style("<p class=\"osa-dt-style\">[^\n]*</p>");
  legacy = std::regex_replace(legacy, add, "");
  legacy = std::regex_replace(legacy, risk, "");
  legacy = std::regex_replace(legacy, style, "");
  const std::string old_intro =
      "Each card\nshows an <b>entry style</b>: <i>Full size</i> on a high-conviction bounce (take the whole position at the start "
      "price,\nstop out and re-enter lower if it fails), or <i>Scale in</i> when the bounce is uncertain (buy a small first piece "
      "and\nadd chunks down to the add price to remediate your cost per share &ndash; never averaging down a full position).";
  const std::string new_intro =
      "Each card\nis <b>one entry</b>: take the whole position at the start price and\nstop out if it fails &ndash; never add to a "
      "position or average down.";
  size_t p = legacy.find(old_intro);
  if(p != std::string::npos) legacy.replace(p, old_intro.size(), new_intro);
  return legacy;
}
void check_one_entry_text(const std::string &one) {
  for(const char *gone : {"Add (cost remediation)", "Risk from blended cost", "Entry: Full size", "Entry: Scale in", "Entry: Hold off",
                          ">Add zone<", "never add below it", "blended cost", "<i>Scale in</i>", "<i>Full size</i>"})
    if(one.find(gone) != std::string::npos) { std::cout << "  one-entry page still has: " << gone << "\n"; CHECK(false); }
}

// One session list from its published CSV: byte-equal with the old OSA's fragment (legacy), and the one-entry form differs
// only in the one-entry items. Returns the number of cards.
int session_parity(const std::string &phase) {
  std::string tmp = tam_root(osa_test::scratch("sip_pages_" + phase));
  std::string csv = text_of(FX + "/published/sip_daytrade_top10_" + phase + ".csv");
  std::string want = text_of(FX + "/expected/sip_daytrade_" + phase + ".inc.html");
  std::string got = session_page(csv, phase, stamp(phase.c_str()), true, tmp);
  CHECK(!want.empty());
  CHECK_PAGE(want, got);
  // the one-entry form: the same rows, ranks and columns (the same cards in the same order), less the one-entry items
  std::vector<sip::Row> rows = rows_from_list_csv(csv);
  set_tam_reports(rows, tmp);
  for(auto &r : rows) sip::single_entry(r);
  int64_t epoch = 0;
  CHECK(stamp_epoch(stamp(phase.c_str()), epoch));
  int sday = 0;
  {
    std::string d = sip::str(rows.at(0), "Session_Day");
    sday = std::atoi((d.substr(0, 4) + d.substr(5, 2) + d.substr(8, 2)).c_str());
  }
  std::string legacy_rows = public_text(render_session(rows, sday, phase, stamp_generated(stamp(phase.c_str())), epoch, true));
  std::string one = session_page(csv, phase, stamp(phase.c_str()), false, tmp);
  CHECK_BYTES(drop_one_entry_items(legacy_rows), one);
  check_one_entry_text(one);
  // same ranking: the rank / ticker pairs of the cards in the same order
  static const std::regex card("<span class=\"osa-dt-rank\">(\\d+)</span><h3>(?:<a [^>]*>)?([A-Z0-9.^=-]+)");
  auto ranks = [](const std::string &h) {
    std::vector<std::string> v;
    for(std::sregex_iterator it(h.begin(), h.end(), card), e; it != e; ++it) v.push_back((*it)[1].str() + " " + (*it)[2].str());
    return v;
  };
  CHECK(ranks(want) == ranks(one));
  fs::remove_all(tmp);
  return (int)ranks(want).size();
}

}  // namespace

// ---- the four session top 10 lists (one test each: ranking, columns, levels and text byte-equal) ----
TEST(pre_market_top10_page_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(day_top10_page_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(after_hours_top10_page_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(overnight_top10_page_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the gainers lists ----
TEST(gainers_pages_match_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the Blended tab (the report) ----
// From the published lists: every byte equal but the "Every analyzed stock" table's sort keys (data-v), which the
// published sip_candidates.csv carries at 4 decimals (the run's own pages, run_pages_match_old_osa_for_a_recorded_run,
// are byte-equal there too)
TEST(report_page_from_published_lists_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- the run's own pages (the old OSA's html stage) on a recorded run ----
// The private_rules core's 20:00:01 run of 12/14 (after hours), replayed with the old OSA's corrections and charts on (the cards
// name their chart files): the after-hours list, the gainers, the archived report page and the watch list, byte-equal.
TEST(run_pages_match_old_osa_for_a_recorded_run) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- A226: the web host's derived-only copies (sip_derived.h) ----
// The texts that quote a vendor value go, with their separator; OSA's thresholds and everything else stay
TEST(a226_vendor_free_text_drops_only_the_quoted_vendor_values) {
  using sip::vendor_free_text;
  CHECK_EQ(vendor_free_text("gapped -3.3%; moved +3.1%; short interest 22% of float"), std::string("gapped -3.3%; moved +3.1%"));
  CHECK_EQ(vendor_free_text("short interest 31% of float; fresh MACD cross"), std::string("fresh MACD cross"));
  CHECK_EQ(vendor_free_text("toxicity 25 (price under $1, market cap under $50M, short float 31%)"),
           std::string("toxicity 25 (price under $1, market cap under $50M)"));
  CHECK_EQ(vendor_free_text("RSI ok; toxicity 5 (short float 40%)"), std::string("RSI ok; toxicity 5"));
  CHECK_EQ(vendor_free_text("short float 31%"), std::string());
  CHECK_EQ(vendor_free_text("market cap under $300M; float under 2M"), std::string("market cap under $300M; float under 2M"));
  CHECK_EQ(vendor_free_text("China small cap (Country CN; market cap $12M)"), std::string("China small cap (Country CN)"));
  CHECK_EQ(vendor_free_text("Squeeze risk (short interest 31% of the float, float 12M): a short can be run over fast"),
           std::string("Squeeze risk: a short can be run over fast"));
  CHECK(sip::vendor_column("Market_Cap") && sip::vendor_column("Float_Shares") && sip::vendor_column("Short_Float") &&
        sip::vendor_column("PE") && !sip::vendor_column("Close") && !sip::vendor_column("RVOL") && !sip::vendor_column("Rel_Volume") &&
        !sip::vendor_column("DT_Squeeze") && !sip::vendor_column("Toxicity"));
  CHECK_EQ(sip::derived_name("screeners/sip/reports/sip_report.inc.html"), std::string("screeners/sip/reports/sip_report_derived.inc.html"));
  CHECK_EQ(sip::derived_name("sip_candidates.csv"), std::string("sip_candidates_derived.csv"));
}

// A recorded run writes a derived copy beside each list and page: the same rows, no vendor column, no quoted vendor
// value; the full files keep theirs (their byte-equal tests above are unchanged)
TEST(a226_run_writes_derived_copies_without_vendor_values) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// What single_entry changes in a published row: the entry state "Add zone" and the exit rules that name the add; the
// levels, the rank and every other field stay
TEST(one_entry_rows_rewrite_only_the_add) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The session scores track how each session's top 10 did: all four sessions (overnight, pre-market, day, after
// hours) are scored, each with its own trades, and the combined day
TEST(session_scores_cover_all_four_sessions) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The published-lists folder: every page whose list is there, under the out root only; the stamp of each list is the
// run that published it (its archive copy)
// a PNG's width and height from its header
std::pair<int, int> png_size(const std::string &path) {
  std::string h = text_of(path);
  if(h.size() < 24 || h.compare(1, 3, "PNG") != 0) return {0, 0};
  auto be = [&](size_t i) { return ((unsigned char)h[i] << 24) | ((unsigned char)h[i + 1] << 16) | ((unsigned char)h[i + 2] << 8) | (unsigned char)h[i + 3]; };
  return {(int)be(16), (int)be(20)};
}
std::vector<std::string> tickers_of(const std::vector<Row> &rows) {
  std::vector<std::string> t;
  for(auto &r : rows) t.push_back(str(r, "Ticker"));
  return t;
}
// one summary timeline from a published list; checks what every timeline must hold and returns what it drew
charts::TimelineInfo timeline(const std::string &dir, std::vector<Row> rows, const std::string &phase, const std::string &st) {
  int64_t e = 0;
  stamp_epoch(st, e);
  charts::DrawOptions o;
  o.archive = false;
  charts::DrawResult dr;
  charts::TimelineInfo info;
  CHECK(charts::write_summary_chart(dir, rows, nullptr, sip::Clock::from(e * 1000000000LL), st, phase, o, dr, &info));
  std::string png = dir + "/screeners/sip/reports/charts/" + charts::summary_chart_name(phase);
  auto sz = png_size(png);
  CHECK_EQ(sz.first, info.width);
  CHECK_EQ(sz.second, info.height);
  if(phase != "" && phase != "night") CHECK(tickers_of(rows) == info.tickers);   // the list's order, best first
  for(auto &l : info.labels) {                         // levels: buy / sell (T1), overnight stop / buy / T1; no add
    CHECK(l.rfind("buy\n", 0) == 0 || l.rfind("sell\n", 0) == 0 || l.rfind("stop\n", 0) == 0 || l.rfind("T1\n", 0) == 0 ||
          l == "buy" || l == "sell");
    CHECK(l.find("add") == std::string::npos && l.find("Add") == std::string::npos && l.find("ADD") == std::string::npos);
  }
  return info;
}

TEST(summary_timelines_match_old_osas_charts) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(render_published_writes_the_page_set) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
