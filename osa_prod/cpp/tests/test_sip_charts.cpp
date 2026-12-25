// SPDX-License-Identifier: GPL-3.0-or-later
// The SIP per-ticker charts (cpp/src/charts, docs/sip_charts.md):
//   * a synthetic pick: the card chart's size and format, and each level line on the PNG row the figure geometry puts
//     it (computed here from the layout constants, not from the drawing code), in its color;
//   * the recorded 20:00 run of 12/14 (fixture sip_plan_2026-12-14_private_rules) drawn with --charts: the files at the paths
//     the /stocks/sip page reads, the plan CSVs byte-equal to the old OSA's including the Chart column, and the card and
//     plan charts against the ones the old OSA drew in that run (fixtures/sip_charts_2026-12-14): same size and format,
//     every level line osa_prod draws on a row where the old OSA drew the same color (osa_prod draws no ADD line, D20);
//   * the retention rule: dated copies by the date in the name, live charts by file time, nothing else touched, a
//     linked chart folder refused, a dry run removes nothing; the typed etc/charts.json.
#include <cairo.h>
#include <unistd.h>
#include <sys/stat.h>
#include <utime.h>

#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

#include "calendar.h"
#include "chart_retention.h"
#include "json_io.h"
#include "sip_charts.h"
#include "sip_run.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;

static std::string temp_dir(const std::string &name) {
  fs::path p = fs::temp_directory_path() / ("osa_test_charts_" + name + "_" + std::to_string(::getpid()));
  fs::remove_all(p);
  fs::create_directories(p);
  return p.string();
}

// A decoded PNG (cairo): RGB per pixel
struct Png {
  int w = 0, h = 0;
  bool rgb24 = false;
  std::vector<uint32_t> px;
  bool load(const std::string &path) {
    cairo_surface_t *s = cairo_image_surface_create_from_png(path.c_str());
    if(cairo_surface_status(s) != CAIRO_STATUS_SUCCESS) { cairo_surface_destroy(s); return false; }
    cairo_surface_flush(s);
    w = cairo_image_surface_get_width(s); h = cairo_image_surface_get_height(s);
    rgb24 = cairo_image_surface_get_format(s) == CAIRO_FORMAT_RGB24;
    int stride = cairo_image_surface_get_stride(s);
    unsigned char *d = cairo_image_surface_get_data(s);
    px.resize((size_t)w * h);
    for(int y = 0; y < h; y++)
      for(int x = 0; x < w; x++) px[(size_t)y * w + x] = *(uint32_t *)(d + (size_t)y * stride + 4 * x) & 0xffffff;
    cairo_surface_destroy(s);
    return true;
  }
  uint32_t at(int x, int y) const { return px[(size_t)y * w + x]; }
};

// #rrggbb at alpha a over white, as drawn
static void blend(const std::string &hex, double a, int rgb[3]) {
  for(int i = 0; i < 3; i++) {
    int c = std::stoi(hex.substr(1 + 2 * i, 2), nullptr, 16);
    rgb[i] = (int)std::lround(a * c + (1 - a) * 255);
  }
}
static bool near(uint32_t p, const int rgb[3], int tol) {
  int r = (p >> 16) & 255, g = (p >> 8) & 255, b = p & 255;
  return std::abs(r - rgb[0]) <= tol && std::abs(g - rgb[1]) <= tol && std::abs(b - rgb[2]) <= tol;
}
// the share of columns x0..x1 of row y in the color
static double row_share(const Png &p, int y, int x0, int x1, const int rgb[3], int tol = 40) {
  if(y < 0 || y >= p.h) return 0;
  int n = 0, hit = 0;
  for(int x = std::max(0, x0); x <= std::min(p.w - 1, x1); x++, n++) if(near(p.at(x, y), rgb, tol)) hit++;
  return n ? (double)hit / n : 0;
}
// the rows where at least `share` of columns x0..x1 are in the color (a horizontal line of that color)
static std::set<int> line_rows(const Png &p, int x0, int x1, const std::string &hex, double alpha, double share) {
  int rgb[3];
  blend(hex, alpha, rgb);
  std::set<int> out;
  for(int y = 0; y < p.h; y++) if(row_share(p, y, x0, x1, rgb) >= share) out.insert(y);
  return out;
}

// ---- a synthetic pick: the geometry -------------------------------------------------------------------------------

static sip::Frame synthetic_bars(int day, cal::Date d) {
  sip::Frame f;
  double prev = 10;
  for(int i = 0; i < 78; i++) {                      // 09:30 .. 15:55, 5 minute bars
    sip::IBar b;
    b.minute = 570 + 5 * i;
    b.day = day;
    b.ts = cal::from_et(d, b.minute);
    b.c = 10 + 0.8 * std::sin(i / 5.0);
    b.o = prev; b.h = std::max(b.o, b.c) + 0.2; b.l = std::min(b.o, b.c) - 0.2; b.v = 1000 + 10 * i;
    prev = b.c;
    f.push_back(b);
  }
  return f;
}

TEST(card_chart_levels_land_on_the_rows_of_the_figure_geometry) {
  std::string tmp = temp_dir("synthetic");
  cal::Date d{2026, 12, 14};
  sip::Frame bars = synthetic_bars(20261214, d);
  sip::Row row = {{"Ticker", "TEST"}, {"Buy_Start", 10.0}, {"Add_Price", 9.8}, {"Stop_Exit", 9.5}, {"Sell_Target_1", 10.5},
                  {"Sell_Target_2", 10.6}, {"Sell_Target_3", 10.7}, {"Sell_Target_4", 10.8},
                  {"Entry_State", "Waiting"}, {"Intraday_Trend", "Bullish"}};
  charts::ChartInfo info;
  CHECK(charts::trade_chart(row, bars, 20261214, "", tmp + "/TEST_intraday.png", tmp + "/TEST_intraday_full.png", 110, -1, &info));
  Png small, full;
  CHECK(small.load(tmp + "/TEST_intraday.png"));
  CHECK(full.load(tmp + "/TEST_intraday_full.png"));
  // the card: 5.4 x 4.2 in at 2 x 110 dpi plus the 0.1 in crop pad on each side; the full chart 16 x 9 in
  CHECK_EQ(small.w, 1232); CHECK_EQ(small.h, 968); CHECK(small.rgb24);
  CHECK_EQ(full.w, 3564); CHECK_EQ(full.h, 2024); CHECK(full.rgb24);
  CHECK_EQ(info.width, 1232); CHECK_EQ(info.height, 968);
  // the y range: the bars' low / high (the averages and VWAP lie inside), 5 % below, 8 % above (no window labels)
  double lo = 1e9, hi = -1e9;
  for(auto &b : bars) { lo = std::min(lo, b.l); hi = std::max(hi, b.h); }
  double span = hi - lo, ymin = lo - 0.05 * span, ymax = hi + 0.08 * span;
  const double H = 4.2 * 220, pad = 0.1 * 220, p_bot = 0.105, p_top = 0.81;
  auto expect_row = [&](double v) { return H + pad - (p_bot + (p_top - p_bot) * (v - ymin) / (ymax - ymin)) * H; };
  std::map<std::string, double> want = {{"BUY", 10.0}, {"STOP", 9.5}, {"T1", 10.5}, {"T4", 10.8}};
  std::set<std::string> drawn;
  for(auto &l : info.levels) {
    drawn.insert(l.name);
    CHECK(want.count(l.name));                       // no ADD (D20), no T2 / T3 on the card
    if(!want.count(l.name)) continue;
    double er = expect_row(want[l.name]);
    if(std::fabs(l.row - er) > 0.01) std::cout << l.name << " row " << l.row << " expected " << er << "\n";
    CHECK(std::fabs(l.row - er) <= 0.01);
    int rgb[3];
    blend(l.color, 0.9, rgb);
    double share = row_share(small, (int)std::floor(er), (int)info.plot_x0 + 2, (int)info.plot_x1 - 2, rgb);
    std::cout << l.name << " at row " << (int)std::floor(er) << ": " << (int)(share * 100) << "% of the plot width\n";
    CHECK(share >= (l.name == "STOP" ? 0.45 : 0.8));  // STOP is dashed (5 on, 3 off)
  }
  CHECK_EQ(drawn.size(), want.size());
  // no ADD line: the row of 9.8 has no green line
  int g[3];
  blend("#0ca30c", 0.9, g);
  CHECK(row_share(small, (int)std::floor(expect_row(9.8)), (int)info.plot_x0 + 2, (int)info.plot_x1 - 2, g) < 0.2);
  // the plan chart of the same pick (a regular session plan, % from the start price): Start at 0 %, no Add line
  charts::ChartInfo pi;
  CHECK(charts::plan_chart(row, tmp + "/TEST_plan_regular_public.png", "regular", -1, 110, &pi));
  Png plan;
  CHECK(plan.load(tmp + "/TEST_plan_regular_public.png"));
  CHECK(plan.rgb24);
  CHECK_EQ(plan.w, pi.width); CHECK_EQ(plan.h, pi.height);
  std::set<std::string> pnames;
  for(auto &l : pi.levels) {
    pnames.insert(l.name);
    int rgb[3];
    blend(l.color, 0.8, rgb);
    double share = row_share(plan, (int)std::floor(l.row), (int)pi.plot_x0 + 2, (int)pi.plot_x1 - 2, rgb, 45);
    std::cout << "plan " << l.name << " " << l.value << "% at row " << (int)std::floor(l.row) << ": " << (int)(share * 100) << "%\n";
    CHECK(share >= (l.name == "Peak T4" ? 0.25 : 0.45));
  }
  CHECK(pnames.count("Start") && pnames.count("Stop") && pnames.count("Sell T1") && pnames.count("Peak T4"));
  CHECK(!pnames.count("Add"));
  // levels in % land in value order (higher % = higher on the chart = smaller row)
  for(auto &a : pi.levels) for(auto &b : pi.levels) if(a.value > b.value) CHECK(a.row < b.row);
  fs::remove_all(tmp);
}

// ---- the recorded run of 12/14 20:00 against the old OSA's charts of that run ------------------------------------------

static std::string fixture(const std::string &name) { return std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/" + name; }

TEST(recorded_run_charts_match_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---- retention ----------------------------------------------------------------------------------------------------

static void touch(const std::string &p, Ts mtime, const std::string &body = "png") {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p) << body;
  struct utimbuf u{(time_t)mtime, (time_t)mtime};
  utime(p.c_str(), &u);
}

TEST(retention_removes_old_charts_only_inside_the_chart_folders) {
  std::string tmp = temp_dir("retention"), root = tmp + "/data";
  Ts now = cal::from_et(cal::Date{2026, 12, 15}, 12 * 60);     // 12:00 ET
  std::string live = root + "/screeners/sip/reports/charts/", arc = root + "/screeners/sip/reports/archive/charts/";
  touch(live + "OLD_intraday.png", now - 8 * 86400);            // a ticker not redrawn for 8 days: removed
  touch(live + "OLD_plan_pre_public.png", now - 30 * 86400);    // removed
  touch(live + "NEW_intraday.png", now - 3600);                 // kept
  touch(live + "EDGE_intraday.png", now - 7 * 86400 + 60);      // 7 days less a minute: kept
  touch(live + "notes.txt", now - 90 * 86400);                  // not a chart: kept
  touch(live + "sub/OLD2_intraday.png", now - 90 * 86400);      // in a sub folder: kept (not walked)
  touch(arc + "AAA_intraday_20261207_200001.png", now);         // dated 12/07: 8 days before 12/15, removed
  touch(arc + "AAA_intraday_20261208_093000.png", now - 90 * 86400);   // 12/08 = 7 days: kept (by the name, not the time)
  touch(arc + "sip_daytrade_summary_20261101_200001.png", now); // removed
  touch(arc + "AAA_intraday_20261214_200001.png", now);         // kept
  touch(root + "/screeners/sip/reports/sip_daytrade_top10.csv", now - 90 * 86400);   // a plan file: never touched
  touch(tmp + "/outside.png", now - 90 * 86400);                // outside the data root
  fs::create_symlink(tmp + "/outside.png", live + "LINK_intraday.png");   // a link: left alone, its target too
  charts::PruneResult dry = charts::prune_charts(root, 7, now, true);
  CHECK(dry.ok);
  CHECK_EQ(dry.removed.size(), 4u);
  CHECK(fs::exists(live + "OLD_intraday.png"));                 // a dry run removes nothing
  charts::PruneResult r = charts::prune_charts(root, 7, now, false);
  CHECK(r.ok);
  std::set<std::string> got(r.removed.begin(), r.removed.end());
  std::set<std::string> want = {"screeners/sip/reports/charts/OLD_intraday.png", "screeners/sip/reports/charts/OLD_plan_pre_public.png",
                                "screeners/sip/reports/archive/charts/AAA_intraday_20261207_200001.png",
                                "screeners/sip/reports/archive/charts/sip_daytrade_summary_20261101_200001.png"};
  for(auto &x : got) std::cout << "removed " << x << "\n";
  CHECK(got == want);
  CHECK(r.bytes == 4 * 3);
  for(std::string k : {live + "NEW_intraday.png", live + "EDGE_intraday.png", live + "notes.txt", live + "sub/OLD2_intraday.png",
                       arc + "AAA_intraday_20261208_093000.png", arc + "AAA_intraday_20261214_200001.png",
                       root + "/screeners/sip/reports/sip_daytrade_top10.csv", tmp + "/outside.png"})
    CHECK(fs::exists(k));
  CHECK(fs::is_symlink(live + "LINK_intraday.png"));
  // a chart folder that is a link (here: to a folder outside the data root) is refused and nothing is removed
  std::string root2 = tmp + "/data2", elsewhere = tmp + "/elsewhere";
  touch(elsewhere + "/OLD_intraday.png", now - 90 * 86400);
  fs::create_directories(root2 + "/screeners/sip/reports");
  fs::create_directory_symlink(elsewhere, root2 + "/screeners/sip/reports/charts");
  charts::PruneResult bad = charts::prune_charts(root2, 7, now, false);
  CHECK(!bad.ok);
  std::cout << bad.error << "\n";
  CHECK(fs::exists(elsewhere + "/OLD_intraday.png"));
  // a linked folder higher up (reports -> elsewhere) is refused too
  std::string root3 = tmp + "/data3", far = tmp + "/far";
  touch(far + "/charts/OLD_intraday.png", now - 90 * 86400);
  fs::create_directories(root3 + "/screeners/sip");
  fs::create_directory_symlink(far, root3 + "/screeners/sip/reports");
  CHECK(!charts::prune_charts(root3, 7, now, false).ok);
  CHECK(fs::exists(far + "/charts/OLD_intraday.png"));
  CHECK(!charts::prune_charts("", 7, now, false).ok);
  CHECK(!charts::prune_charts("/", 7, now, false).ok);
  CHECK(!charts::prune_charts(root, 0, now, false).ok);
  // no chart folders yet: nothing to do
  std::string empty = tmp + "/empty";
  fs::create_directories(empty);
  charts::PruneResult e = charts::prune_charts(empty, 7, now, false);
  CHECK(e.ok); CHECK(e.removed.empty());
  fs::remove_all(tmp);
}

TEST(charts_config_is_typed) {
  charts::ChartsConfig c;
  std::string why;
  CHECK(charts::parse_charts_config(J::object(), c, why));
  CHECK_EQ(c.retention_days, 7L); CHECK(c.archive_copies); CHECK(c.plan_charts); CHECK(c.dpi == 110);
  CHECK(charts::parse_charts_config(J{{"retention_days", 3}, {"archive_copies", false}, {"dpi", 96}}, c, why));
  CHECK_EQ(c.retention_days, 3L); CHECK(!c.archive_copies); CHECK(c.dpi == 96);
  for(J bad : {J{{"retention_day", 3}}, J{{"retention_days", 0}}, J{{"retention_days", 91}}, J{{"retention_days", 2.5}},
               J{{"retention_days", "7"}}, J{{"archive_copies", 1}}, J{{"dpi", 500}}, J::array()}) {
    charts::ChartsConfig keep;
    keep.retention_days = 5;
    why.clear();
    CHECK(!charts::parse_charts_config(bad, keep, why));
    CHECK(!why.empty());
    CHECK_EQ(keep.retention_days, 5L);               // nothing applied
  }
  // the repo's etc/charts.json loads
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/charts.json", j));
  CHECK(charts::parse_charts_config(j, c, why));
  // a missing file is the defaults; a bad file is refused
  std::string tmp = temp_dir("cfg");
  CHECK(charts::load_charts_config(tmp, c, why));
  CHECK_EQ(c.retention_days, 7L);
  fs::create_directories(tmp + "/etc");
  std::ofstream(tmp + "/etc/charts.json") << "{\"retention_days\": \"a week\"}";
  CHECK(!charts::load_charts_config(tmp, c, why));
  fs::remove_all(tmp);
}

TEST_MAIN()
