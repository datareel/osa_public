// SPDX-License-Identifier: GPL-3.0-or-later
// test_tam_pages: the TAM report pages and charts (CHANGELOG A218; cpp/src/data/tamreport tam_render, tam_chart)
// against the old OSA's own output of its main core's TAM run of 12/18/2026 20:30:21 (osa_tam_report, the last run
// before osa_prod took the job), cpp/tests/fixtures/tam_pages_2026-12-18:
//   <SYM>/<SYM>_{bars,options,summary,gamma_by_strike,catalysts}_20261218_203021.csv   the inputs (rebuilt as
//        test_tam_report rebuilds them: tam_fixture.h) of three tickers: CHYM (analyst catalysts, options),
//        WYFI (a squeeze target, options), LHAI (a stock under a dollar, no options)
//   <SYM>/<SYM>.inc.html, <SYM>.html   the old OSA's ticker report (the fragment and the page; <SYM>_report_<stamp>.html
//        was the same bytes as <SYM>.html)
//   all_stocks_summary.inc.html, all_stocks_summary.html   the old OSA's summary page after that run (every ticker of
//        the merged summary); osa_trend.css   the stylesheet
// Checked byte for byte: each ticker's .inc.html, .html and _report_<stamp>.html; the stylesheet; the summary page,
// rebuilt from its own rows: the rows of earlier runs are put back as the merged all_stocks_summary.csv, the 12/18
// rows of the other tickers are given as the run's rows, and the three tickers' rows are computed again.
// The charts: both PNGs are written with the old OSA's sizes (1650 x 1870, 1540 x 990 pixels); their pixels are not
// compared here (the rebuilt News catalysts carry the run day, not their own time; see CHANGELOG A218).
// A238: the gamma charts of a thin chain (cpp/tests/fixtures/tam_gamma_2026-12-22: BEEM's inputs of osa_prod's TAM run of
// 12/22/2026 20:35:05, three strikes with open interest, one of them within 30% of the price): the drawn data
// (chart::gamma_plot: strikes, net GEX, bar width, x range, unit, the header's wording) against the reviewed golden
// BEEM/gamma_plot_expected.txt, and synthetic chains (one strike, two strikes far apart, calls only, puts only, a tiny
// $ gamma, a normal chain, a chain with no open interest).
// A239: each bar's width from its nearest drawn neighbour (an uneven chain: no two bars overlap), and the header's
// wording is the summary's whole chain Gamma_Concentration plus a note when the window hides gamma or there is none.
// Also (A218): every TAM card's symbol (the TAM plan book's active plans) is in the TAM report run and gets the FAM
// company report, so its card links both (fam_fundamentals/: two of the old OSA's FAM fundamentals cache entries).
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <filesystem>
#include <set>

#include "hold_famreport.h"
#include "hold_run.h"
#include "json_io.h"
#include "tam_inputs.h"
#include "tam_fixture.h"
#include "tam_chart.h"
#include "tam_render.h"
#include "tam_watchlist.h"
#include "test_main.h"

using namespace osa::tamr;
namespace fs = std::filesystem;
namespace hdata = osa::hdata;

static const std::string FX = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/tam_pages_2026-12-18";
static const std::string STAMP = "20261218_203021", GENERATED = "2026-12-18 20:30:21", TODAY = "2026-12-18";
static const std::vector<std::string> TICKERS = {"CHYM", "WYFI", "LHAI"};

static std::string first_difference(const std::string &a, const std::string &b) {
  size_t i = 0;
  while(i < a.size() && i < b.size() && a[i] == b[i]) i++;
  if(i == a.size() && i == b.size()) return "";
  size_t from = i > 60 ? i - 60 : 0;
  return "at byte " + std::to_string(i) + " (sizes " + std::to_string(a.size()) + " / " + std::to_string(b.size()) + "):\n    want ..." +
         a.substr(from, 120) + "...\n    got  ..." + b.substr(from, 120) + "...";
}
static bool same_bytes(const std::string &what, const std::string &want_path, const std::string &got_path) {
  std::string w = tamfx::text_of(want_path), g = tamfx::text_of(got_path);
  std::string d = w.empty() ? "nothing to compare with" : first_difference(w, g);
  std::cout << "  " << what << ": " << (d.empty() ? "byte-equal (" + std::to_string(w.size()) + " bytes)" : "DIFFERS " + d) << "\n";
  return d.empty();
}
// a PNG's width and height from its IHDR chunk
static bool png_size(const std::string &path, uint32_t &w, uint32_t &h) {
  std::string t = tamfx::text_of(path);
  if(t.size() < 24 || t.compare(1, 3, "PNG") != 0) return false;
  auto be = [&](size_t o) {
    return (static_cast<uint32_t>(static_cast<unsigned char>(t[o])) << 24) | (static_cast<uint32_t>(static_cast<unsigned char>(t[o + 1])) << 16) |
           (static_cast<uint32_t>(static_cast<unsigned char>(t[o + 2])) << 8) | static_cast<uint32_t>(static_cast<unsigned char>(t[o + 3]));
  };
  w = be(16);
  h = be(20);
  return true;
}

// the rows of the old OSA's summary page (its <script type="application/json"> data)
static J page_rows(const std::string &inc) {
  const std::string open = "<script type=\"application/json\" id=\"osa-summary-data\">";
  size_t a = inc.find(open);
  if(a == std::string::npos) return J::array();
  a += open.size();
  size_t b = inc.find("</script>", a);
  return J::parse(inc.substr(a, b - a))["rows"];
}
// a cell as pandas wrote it to the CSV (float repr, ints, True / False, text quoted as needed; None empty)
static std::string csv_cell(const J &v) {
  if(v.is_null()) return "";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_float()) return hdata::py_repr(v.get<double>());
  if(v.is_number()) return std::to_string(v.get<long long>());
  return hdata::csv_field(v.get<std::string>(), false);
}

// the summary page: byte for byte but two numbers of LHAI's row in the page data. LHAI is a stock under a dollar
// and its bars CSV kept prices to 4 decimals, so the rebuilt ATR / ADX move in the 9th significant digit: its Stop and
// ADX_14 (0.7518285751752193 vs 0.7518285751868994, 33.01848107580583 vs 33.01848105763308; the ticker page shows
// both to 2 decimals, byte-equal above). Everything else, the other 262 rows included, is compared byte for byte.
static bool same_summary(const std::string &what, const std::string &want_path, const std::string &got_path) {
  std::string w = tamfx::text_of(want_path), g = tamfx::text_of(got_path);
  if(w == g) return same_bytes(what, want_path, got_path);
  const std::string open = "<script type=\"application/json\" id=\"osa-summary-data\">";
  size_t wa = w.find(open), ga = g.find(open);
  if(wa == std::string::npos || ga == std::string::npos) return same_bytes(what, want_path, got_path);
  size_t wb = w.find("</script>", wa), gb = g.find("</script>", ga);
  bool shell = w.substr(0, wa) == g.substr(0, ga) && w.substr(wb) == g.substr(gb);
  J wd = J::parse(w.substr(wa + open.size(), wb - wa - open.size())), gd = J::parse(g.substr(ga + open.size(), gb - ga - open.size()));
  int same = 0, close = 0, other = 0;
  bool shape = wd["generated"] == gd["generated"] && wd["rows"].size() == gd["rows"].size();
  for(size_t i = 0; shape && i < wd["rows"].size(); i++) {
    const J &a = wd["rows"][i], &b = gd["rows"][i];
    if(a.size() != b.size()) shape = false;
    for(auto it = a.begin(); shape && it != a.end(); ++it) {
      if(!b.contains(it.key())) { shape = false; break; }
      const J &x = it.value(), &y = b[it.key()];
      if(hdata::py_dumps(x) == hdata::py_dumps(y)) { same++; continue; }
      if(a["Ticker"] == "LHAI" && x.is_number_float() && y.is_number_float() &&
         std::fabs(x.get<double>() - y.get<double>()) <= 1e-7 * std::fabs(x.get<double>())) {
        close++;
        std::cout << "    LHAI " << it.key() << ": " << hdata::py_repr(x.get<double>()) << " vs " << hdata::py_repr(y.get<double>()) << "\n";
      } else other++;
    }
  }
  std::cout << "  " << what << ": the page around the data " << (shell ? "byte-equal" : "DIFFERS") << "; data " << same << " fields byte-equal, " << close
            << " of LHAI within 1e-7, " << other << " differ" << (shape ? "" : ", SHAPE differs") << "\n";
  return shell && shape && other == 0 && close <= 2;
}

TEST(tam_pages_ticker_reports_match_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A221 (the owner 12/22): the public copy of each ticker report, <SYM>_public.inc.html, and the derived-only gamma
// chart, <SYM>_gamma_public_<stamp>.png: no vendor raw number (short % of float, days to cover, call / put open
// interest). The full fragment and the full chart are unchanged (byte-equal above).
static bool vendor_text(const std::string &t) {
  std::string l;
  for(char c : t) l += static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  for(const char *w : {"float", "days to cover", "open interest", "openinterest", "dtc", "short %", "short interest"})
    if(l.find(w) != std::string::npos) return true;
  return false;
}
TEST(tam_pages_public_copy_and_derived_gamma_chart) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_pages_summary_page_matches_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_pages_without_charts) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A218: a TAM card (an active plan of the TAM book, not in the top 10 or a watch list) links its technical report and
// its company report: the TAM report run and the FAM company reports cover every TAM card symbol
TEST(tam_pages_every_tam_card_links_both_reports) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---------------- A238: the gamma charts of thin chains ----------------
static const std::string GFX = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/tam_gamma_2026-12-22";
static const std::string GSTAMP = "20261222_203505", GGENERATED = "2026-12-22 20:35:05", GTODAY = "2026-12-22";

// a gamma by strike CSV read back as the analysis keeps it (numbers)
static ByStrike by_strike_of(const std::string &path) {
  ByStrike bs;
  auto rows = tamfx::rows_of(path);
  if(rows.empty()) return bs;
  bs.cols = rows[0];
  for(size_t i = 1; i < rows.size(); i++) {
    std::vector<J> r;
    for(auto &c : rows[i]) r.push_back(J(c.empty() ? NAN : std::stod(c)));
    bs.rows.push_back(r);
  }
  return bs;
}
// a synthetic gamma by strike: (strike, call OI, put OI, call GEX, put GEX) per row, Net_GEX = call + put
static ByStrike synth(const std::vector<std::array<double, 5>> &rows) {
  ByStrike bs;
  bs.cols = {"Strike", "Call_GEX", "Put_GEX", "Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Net_GEX"};
  for(auto &r : rows) bs.rows.push_back({J(r[0]), J(r[3]), J(r[4]), J(static_cast<long long>(r[1])), J(static_cast<long long>(r[2])), J(0.0), J(0.0), J(r[3] + r[4])});
  return bs;
}
static std::string f6(double v) {
  char b[64];
  std::snprintf(b, sizeof b, "%.6f", v);
  return b;
}
// the drawn data as the golden keeps it
static std::string plot_text(const chart::GammaPlot &p, const chart::GammaPublicText &t) {
  std::string o = std::string("thin ") + (p.thin ? "1" : "0") + "\nunit " + p.unit + "\nscale " + f6(p.scale) + "\nwidth " + f6(p.width) + "\nx " +
                  f6(p.xmin) + " " + f6(p.xmax) + "\ny " + f6(p.ymin) + " " + f6(p.ymax) + "\ncall_share " + f6(p.call_share) +
                  "\nconcentration " + p.concentration + "\n";
  for(size_t i = 0; i < p.strikes.size(); i++) o += "bar " + f6(p.strikes[i]) + " " + f6(p.net[i]) + "\n";
  o += "title " + t.title + "\npanel_label " + t.panel_label + "\n";
  for(auto &l : t.legend) o += "legend " + l + "\n";
  return o;
}
static bool has_strike(const chart::GammaPlot &p, double k) {
  for(double s : p.strikes)
    if(std::fabs(s - k) < 1e-9) return true;
  return false;
}
static bool bars_inside(const chart::GammaPlot &p) {   // A239: each bar at its own width
  for(size_t i = 0; i < p.strikes.size(); i++) {
    double w = i < p.widths.size() ? p.widths[i] : p.width;
    if(p.strikes[i] - w / 2 < p.xmin || p.strikes[i] + w / 2 > p.xmax) return false;
  }
  return true;
}

static bool no_overlap(const chart::GammaPlot &p);

TEST(tam_gamma_thin_chain_beem_golden) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(tam_gamma_thin_chain_cases) {
  // one strike at the price: drawn, a default width (kOneStrikeWidth of the strike), the range around it
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{10, 5, 0, 300, 0}}), 10, NAN, NAN);
    CHECK(p.thin);
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(1));
    CHECK(std::fabs(p.width - 1.0) < 1e-12);
    CHECK(bars_inside(p) && p.xmin < 9.5 && p.xmax > 10.5);
    CHECK(p.unit == "$" && std::fabs(p.net[0] - 300) < 1e-12);
    CHECK(p.concentration == "call heavy");
  }
  // one strike far from the price: drawn (outside the 30% window), the width capped by the range
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{20, 0, 4, 0, -2500}, {12, 0, 0, 0, 0}}), 10, NAN, NAN);
    CHECK(p.thin);
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(1));
    CHECK(has_strike(p, 20) && bars_inside(p) && p.xmin < 10);
    CHECK(std::fabs(p.width - chart::kThinWidthCap * 10) < 1e-12);
    CHECK(p.unit == "$K" && std::fabs(p.net[0] + 2.5) < 1e-12);
    CHECK(p.concentration == "put heavy");
  }
  // two strikes far apart: both drawn, the width capped (not 0.8 x 45), the zero rows between them not drawn
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{5, 2, 0, 40, 0}, {20, 0, 0, 0, 0}, {25, 0, 0, 0, 0}, {50, 0, 3, 0, -10}}), 20, 50, 5);
    CHECK(p.thin);
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(2));
    CHECK(has_strike(p, 5) && has_strike(p, 50) && !has_strike(p, 20));
    CHECK(std::fabs(p.width - chart::kThinWidthCap * 45) < 1e-12);
    CHECK(bars_inside(p));
    CHECK(p.concentration == "call heavy");   // 40 / (40 + 10) = 0.8
  }
  // calls only: every bar up, call heavy
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{9, 1, 0, 50, 0}, {10, 2, 0, 80, 0}, {11, 1, 0, 30, 0}}), 10, 11, NAN);
    CHECK(p.thin);
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(3));
    for(double v : p.net) CHECK(v > 0);
    CHECK(std::fabs(p.width - chart::kThinWidthCap * 2) < 1e-12);   // 0.8 x 1 capped by the range (9 to 11)
    CHECK(p.ymin < 0 && p.ymax > 80);   // 0 is on the axis
    CHECK(p.concentration == "call heavy" && std::fabs(p.call_share - 1) < 1e-12);
  }
  // puts only: every bar down, put heavy
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{9, 0, 1, 0, -50}, {11, 0, 2, 0, -70}}), 10, NAN, 9);
    CHECK(p.thin);
    for(double v : p.net) CHECK(v < 0);
    CHECK(p.concentration == "put heavy" && std::fabs(p.call_share) < 1e-12);
    CHECK(p.ymax > 0 && p.ymin < -70);
  }
  // a tiny $ gamma: the $ unit, the values as they are (not rounded to 0), the label says $
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{1, 1, 0, 0.004, 0}, {1.5, 0, 1, 0, -0.0001}}), 1.2, NAN, NAN);
    CHECK(p.unit == "$" && p.scale == 1);
    CHECK(std::fabs(p.net[0] - 0.004) < 1e-15 && std::fabs(p.net[1] + 0.0001) < 1e-15);
    CHECK(p.ymax > 0.004 && p.ymin < -0.0001);
    CHECK(chart::gamma_panel_label(p.unit) == "Net gamma exposure, calls - puts\n($ per 1% move)");
    CHECK(p.concentration == "call heavy");
  }
  // a normal chain: the old OSA's 30% window (the far strike with open interest is left out), the median spacing, $M
  {
    std::vector<std::array<double, 5>> rows;
    for(int k = 60; k <= 140; k += 2) rows.push_back({static_cast<double>(k), 100, 100, 3e6, -1e6});
    rows.push_back({300, 50, 0, 1e5, 0});
    chart::GammaPlot p = chart::gamma_plot(synth(rows), 100, 110, 90);
    CHECK(!p.thin);
    CHECK(!has_strike(p, 300) && has_strike(p, 70) && has_strike(p, 130) && !has_strike(p, 68));
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(31));
    CHECK(std::fabs(p.width - 1.6) < 1e-12);
    CHECK(p.unit == "$M" && std::fabs(p.net[0] - 2) < 1e-12);
    CHECK(std::fabs(p.xmin - (69.2 - 0.05 * 61.6)) < 1e-9 && std::fabs(p.xmax - (130.8 + 0.05 * 61.6)) < 1e-9);
    CHECK(p.concentration == "call heavy");
  }
  // no open interest anywhere: the window as before, no wording (n/a)
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{9, 0, 0, 0, 0}, {10, 0, 0, 0, 0}}), 10, NAN, NAN);
    CHECK_EQ(p.strikes.size(), static_cast<size_t>(2));
    CHECK(p.concentration == "n/a" && p.unit == "$M");
  }
  // the public text takes the drawn data's unit; its wording is the summary's (A239), else the whole chain's
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{9, 0, 1, 0, -50}}), 10, NAN, 9);
    J gamma{{"Call_Wall", NAN}, {"Put_Wall", 9.0}, {"Gamma_Squeeze_Risk", "Low"}, {"Gamma_Squeeze_Score", 1}, {"Gamma_Concentration", "Put heavy"}};
    chart::GammaPublicText t = chart::gamma_public_text("XYZ", 10, gamma, J{{"Short_Squeeze_Risk", "Low"}, {"Short_Squeeze_Score", 1}}, GENERATED, TODAY, &p);
    CHECK(t.title.find("gamma put heavy\n") != std::string::npos);   // every strike drawn: no note
    CHECK(t.panel_label.find("($ per 1% move)") != std::string::npos);
    CHECK(chart::gamma_public_text("XYZ", 10, gamma, J::object(), GENERATED, TODAY).panel_label.find("($M per 1% move)") != std::string::npos);
    J nosum = gamma;
    nosum.erase("Gamma_Concentration");
    CHECK(chart::gamma_header_wording(p, nosum) == "put heavy");   // no summary value: the chain's own
  }
}

// ---------------- A239: bar widths from each bar's neighbours; the header's wording is the summary's ----------------
// no two drawn bars overlap: for each adjacent pair the left bar's right edge is left of the right bar's left edge
static bool no_overlap(const chart::GammaPlot &p) {
  if(p.widths.size() != p.strikes.size()) return false;
  for(size_t i = 1; i < p.strikes.size(); i++)
    if(!(p.strikes[i - 1] + p.widths[i - 1] / 2 < p.strikes[i] - p.widths[i] / 2)) return false;
  return true;
}
static double width_at(const chart::GammaPlot &p, double k) {
  for(size_t i = 0; i < p.strikes.size(); i++)
    if(std::fabs(p.strikes[i] - k) < 1e-9) return p.widths[i];
  return NAN;
}
// the analysis's whole chain wording (tam_analysis analyze_gamma: no call gamma is a call share of 0, the old OSA's)
static std::string chain_wording(const ByStrike &bs) {
  double c = 0, q = 0;
  for(auto &r : bs.rows) { c += r[1].get<double>(); q += r[2].get<double>(); }
  return gamma_concentration(c ? c / (c - q) : 0.0);
}

TEST(tam_gamma_uneven_spacing_and_header) {
  // WYFI-like uneven spacing (12/22: 1, 1.5, 2.5 and 5 apart): a normal chain with 2.5 steps and 1-wide strikes
  // around the price. Before A239 every bar was 0.8 x the median spacing (2.0), so 99, 100 and 101 overlapped.
  {
    std::vector<std::array<double, 5>> rows;
    for(double k : {80.0, 82.5, 85.0, 87.5, 90.0, 92.5, 95.0, 97.5, 99.0, 100.0, 101.0, 102.5, 105.0, 107.5, 110.0, 112.5, 115.0, 117.5, 120.0, 125.0})
      rows.push_back({k, 100, 80, 2e6, -1e6});
    chart::GammaPlot p = chart::gamma_plot(synth(rows), 100, 110, 90);
    CHECK(!p.thin);
    CHECK_EQ(p.strikes.size(), rows.size());
    CHECK(no_overlap(p));
    CHECK(std::fabs(width_at(p, 100) - 0.8) < 1e-12 && std::fabs(width_at(p, 99) - 0.8) < 1e-12 && std::fabs(width_at(p, 101) - 0.8) < 1e-12);
    CHECK(std::fabs(width_at(p, 97.5) - 0.8 * 1.5) < 1e-12);                                // its nearest neighbour, 99
    CHECK(std::fabs(width_at(p, 85) - 2.0) < 1e-12 && std::fabs(width_at(p, 115) - 2.0) < 1e-12);   // even steps: the old OSA's width
    CHECK(std::fabs(width_at(p, 125) - 2.0) < 1e-12);   // an edge bar: its one neighbour (5), capped at 0.8 x the median
    CHECK(std::fabs(p.width - 2.0) < 1e-12);
    CHECK(bars_inside(p));
    // every strike is in the window: the header is the summary's wording, no note
    J gamma{{"Gamma_Concentration", chain_wording(synth(rows))}};
    CHECK(chart::gamma_header_wording(p, gamma) == "call heavy");
    // both charts draw it (scratch PNGs at their sizes)
    std::string root = osa_test::scratch("tam_gamma_uneven");
    J g2{{"Call_Wall", 110.0}, {"Put_Wall", 90.0}, {"Gamma_Squeeze_Risk", "Low"}, {"Gamma_Squeeze_Score", 1}, {"Gamma_Concentration", "Call heavy"}};
    J sj{{"Short_Squeeze_Risk", "Low"}, {"Short_Squeeze_Score", 1}};
    CHECK(chart::plot_gamma_chart("XYZ", synth(rows), 100, g2, sj, GENERATED, TODAY, root + "/full.png"));
    CHECK(chart::plot_gamma_public_chart("XYZ", synth(rows), 100, g2, sj, GENERATED, TODAY, root + "/public.png"));
    uint32_t w = 0, h = 0;
    CHECK(png_size(root + "/full.png", w, h) && w == 1540u && h == 990u);
    CHECK(png_size(root + "/public.png", w, h) && w == 1540u && h == 770u);
    if(!std::getenv("OSA_TEST_KEEP")) fs::remove_all(root);
  }
  // a thin uneven chain: 1 and 1.5 close, 10 far: the close pair narrow, the far bar wider (capped), none overlap
  {
    chart::GammaPlot p = chart::gamma_plot(synth({{1, 0, 3, 0, -20}, {1.5, 2, 0, 15, 0}, {10, 5, 0, 60, 0}}), 2, 10, 1);
    CHECK(p.thin);
    CHECK(no_overlap(p) && bars_inside(p));
    CHECK(std::fabs(width_at(p, 1) - 0.4) < 1e-12 && std::fabs(width_at(p, 1.5) - 0.4) < 1e-12);
    CHECK(width_at(p, 10) > 0.4 && width_at(p, 10) <= chart::kThinWidthCap * 9 + 1e-12);
  }
  // the 6-chart case (12/22 BE, NIO, NXE, PL, SOXL, WULF): the window's strikes are put heavy, the whole chain (far
  // calls outside the window) is call heavy. The header says the summary's call heavy and that the chart shows only
  // the window; the drawn strikes' own wording is kept apart (concentration)
  {
    std::vector<std::array<double, 5>> rows;
    for(int k = 80; k <= 120; k += 5) rows.push_back({static_cast<double>(k), 10, 200, 1e5, -2e6});
    rows.push_back({200, 5000, 0, 6e7, 0});
    rows.push_back({250, 3000, 0, 4e7, 0});
    ByStrike bs = synth(rows);
    chart::GammaPlot p = chart::gamma_plot(bs, 100, 200, 90);
    CHECK(!p.thin && !has_strike(p, 200) && !has_strike(p, 250));
    CHECK(p.concentration == "put heavy");
    CHECK(chain_wording(bs) == "Call heavy" && p.chain_concentration == "call heavy");
    CHECK(p.hidden_share > 0.5);
    J gamma{{"Call_Wall", 200.0}, {"Put_Wall", 90.0}, {"Gamma_Squeeze_Risk", "Moderate"}, {"Gamma_Squeeze_Score", 3}, {"Gamma_Concentration", chain_wording(bs)}};
    CHECK(chart::gamma_header_wording(p, gamma) == "call heavy (chart shows strikes within 30% of price)");
    chart::GammaPublicText t = chart::gamma_public_text("XYZ", 100, gamma, J{{"Short_Squeeze_Risk", "Low"}, {"Short_Squeeze_Score", 1}}, GENERATED, TODAY, &p);
    CHECK(t.title.find("Gamma squeeze Moderate (3/5), gamma call heavy (chart shows strikes within 30% of price)\n") != std::string::npos);
    CHECK(t.title.find("put heavy") == std::string::npos);
    // the public copy: no raw open interest or IV in its text
    for(auto &x : std::vector<std::string>{t.title, t.panel_label, t.x_label, t.footer}) CHECK(!vendor_text(x));
    for(auto &l : t.legend) CHECK(!vendor_text(l));
    // a sliver outside the window (under 1% of the chain's gamma) gets no note
    rows.pop_back();
    rows.back() = {200, 1, 0, 1e4, 0};
    chart::GammaPlot q = chart::gamma_plot(synth(rows), 100, 200, 90);
    CHECK(q.hidden_share > 0 && q.hidden_share < chart::kHiddenGammaNote);
    CHECK(chart::gamma_header_wording(q, J{{"Gamma_Concentration", "Put heavy"}}) == "put heavy");
  }
  // no gamma at all (12/22 BLNK, CASS, GCTS, MO, RSVR, SLQT, WDAY: open interest but GEX 0 everywhere): the
  // analysis says Put heavy (a call share of 0, as the old OSA's; its summary goldens keep it), the header says the same
  // and that the chain has no gamma
  {
    ByStrike bs = synth({{9, 0, 0, 0, 0}, {10, 2, 0, 0, 0}, {11, 0, 0, 0, 0}});
    chart::GammaPlot p = chart::gamma_plot(bs, 10, 10, NAN);
    CHECK(p.chain_no_gamma && p.concentration == "n/a");
    CHECK(chain_wording(bs) == "Put heavy" && gamma_concentration(0.0) == "Put heavy");
    CHECK(p.chain_concentration == "put heavy");
    J gamma{{"Call_Wall", 10.0}, {"Put_Wall", NAN}, {"Gamma_Squeeze_Risk", "Low"}, {"Gamma_Squeeze_Score", 0}, {"Gamma_Concentration", "Put heavy"}};
    CHECK(chart::gamma_header_wording(p, gamma) == "put heavy (no gamma in the chain)");
    chart::GammaPublicText t = chart::gamma_public_text("XYZ", 10, gamma, J{{"Short_Squeeze_Risk", "Low"}, {"Short_Squeeze_Score", 1}}, GENERATED, TODAY, &p);
    CHECK(t.title.find("gamma put heavy (no gamma in the chain)\n") != std::string::npos);
    CHECK(no_overlap(p));
  }
}

// A431: the watch list pages and the user's index against the old OSA's program over the same made-up summary
// (cpp/tests/fixtures/tam_watchlists: no real list), byte for byte
TEST(tam_watch_list_pages_golden) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
