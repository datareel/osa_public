/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// osa_news_learn: the nightly news runner-learning job in C++ (11/19/2026, the owner: "All prod is on CPP"; the port of
// osa_public's osa_news.sh learn, python/osa_news/osa_news/learn, the reference). Every trading day: what ran,
// what we knew before it ran, what we did and what we missed; the closed-market run priors; the phrase database.
//
//   osa_news_learn [--day D | --last | --from D --to D] [--data-out DIR] [--offline] [--rollup-only] [--min-n N] [--now EPOCH]
//                  [--queue DAY] [--csv DIR]
//
//   --queue DAY   rank the closed-market items waiting for DAY's open by run probability -> <out>/priors/queue_<DAY>.json
//   --csv DIR     also export runners.csv, news_volume.csv, closed_market_items.csv into DIR
//
// Reads $OSA_DATA (read only: the news store, the hot list events, the facts, the calibration, the SIP list
// archives, the trading ledgers); writes only under its output folder (--data-out, else $OSA_LEARN_OUT, else
// $OSA_DATA/learn): runners/<day>.jsonl, phrases/items/<day>.jsonl, priors/, trends.json, phrases/. Minute bars
// from Alpaca market data (feed sip; APCA_API_KEY_ID / APCA_API_SECRET_KEY from the environment: osa_keys.sh),
// cached under <out>/cache/bars (the Python job's cache files). Records are append-only (a rerun adds only new keys).
// ----------------------------------------------------------- //
#include <cstdio>
#include <iostream>
#include <string>

#include "learn_job.h"
#include "learn_rollups.h"

using osl::J;

static void usage() {
  std::cout << "osa_news_learn [--day D | --last | --from D --to D] [--data-out DIR] [--offline] [--rollup-only] [--min-n N] [--now EPOCH]\n"
               "               [--queue DAY] [--csv DIR]\n";
}

int main(int argc, char **argv) {
  nh::set_eastern();
  std::string day, first, last, out_arg, queue_day, csv_dir;
  bool offline = false, rollup_only = false, last_day = false;
  long long min_n = 5;
  double now = 0;
  int failed = 0;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() { return i + 1 < argc ? std::string(argv[++i]) : std::string(); };
    if(a == "--day") day = val();
    else if(a == "--last") last_day = true;       // the last trading day before today (the nightly run)
    else if(a == "--from") first = val();
    else if(a == "--to") last = val();
    else if(a == "--data-out") out_arg = val();
    else if(a == "--offline") offline = true;
    else if(a == "--rollup-only") rollup_only = true;
    else if(a == "--min-n") min_n = std::stoll(val());
    else if(a == "--queue") queue_day = val();
    else if(a == "--csv") csv_dir = val();
    else if(a == "--now") now = std::stod(val());          // tests: the clock the day's completeness is judged by
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_news_learn: unknown option " << a << "\n"; usage(); return 64; }
  }
  std::string data = nh::data_dir();
  std::string out = osl::out_dir(out_arg, data);
  std::string news = nh::abspath(nh::news_root(data));
  if(nh::abspath(out).rfind(news, 0) == 0) { std::cout << "learn: refusing to write inside the news database\n"; return 2; }
  nh::makedirs(out);
  if(last_day) day = osl::prev_trading_days(osl::dstr(nh::local_day_num(nh::time_time())), 1, osl::holidays(data))[0];
  if(!rollup_only) {
    auto hol = osl::holidays(data);
    std::vector<std::string> days;
    if(!day.empty()) days = {day};
    else {
      auto nd = osl::news_days(data);
      std::string f = !first.empty() ? first : (nd.empty() ? std::string() : nd.front());
      std::string l = !last.empty() ? last : osl::dstr(nh::local_day_num(nh::time_time()) - 1);
      if(!f.empty()) days = osl::trading_days(f, l, hol);
    }
    std::unique_ptr<osl::AlpacaFetch> fetch;
    if(!offline) fetch = std::make_unique<osl::AlpacaFetch>();
    osl::BarCache cache(out + "/cache/bars", fetch.get());
    osl::Learn L(data, out, &cache, now);
    for(auto &d : days) {
      double t0 = nh::time_time();
      try {
        J r = L.run_day(d);
        for(auto &l : nh::logs().drain()) std::cerr << l[0].get<std::string>() << " " << l[1].get<std::string>() << "\n";
        std::string tail = fetch ? ", " + std::to_string(fetch->requests) + " requests so far" : "";
        std::cout << d << ": " << nh::dumps_sorted(r) << " (" << nh::fmt("%.0f", nh::time_time() - t0) << "s" << tail << ")" << std::endl;
      } catch(const std::exception &e) {
        for(auto &l : nh::logs().drain()) std::cerr << l[0].get<std::string>() << " " << l[1].get<std::string>() << "\n";
        std::string m = e.what();
        std::cout << d << ": FAILED " << m.substr(0, 200) << std::endl;
        failed++;
      }
    }
    cache.flush();
  }
  J p = osl::priors_build(out);
  J t = osl::trends_build(out);
  J ph = osl::phrases_build(out, min_n, day);
  auto n = [](const J &d, const char *k) { return d.contains(k) ? nh::repr(d[k]) : std::string("0"); };
  if(failed) std::cerr << "osa_news_learn: " << failed << " day(s) FAILED\n";
  std::cout << "priors: " << n(p, "items") << " closed-market items; trends: " << n(t, "days") << " days; phrases: " << n(ph, "items") << " items" << std::endl;
  if(!queue_day.empty()) {
    std::unique_ptr<osl::AlpacaFetch> fetch;
    if(!offline) fetch = std::make_unique<osl::AlpacaFetch>();
    osl::BarCache cache(out + "/cache/bars", fetch.get());
    osl::Learn L(data, out, &cache, now);
    std::vector<J> ranked = osl::rank_queue(out, L.queue(queue_day));
    for(auto &l : nh::logs().drain()) std::cerr << l[0].get<std::string>() << " " << l[1].get<std::string>() << "\n";
    cache.flush();
    std::string path = out + "/priors/queue_" + queue_day + ".json";
    osl::write_json_file(path, J(ranked));
    std::cout << "queue " << queue_day << ": " << ranked.size() << " items ranked -> " << path << std::endl;
    for(size_t i = 0; i < ranked.size() && i < 15; i++) {
      const J &r = ranked[i];
      std::string sym = nh::repr(osl::get(r, "symbol"));
      while(nh::ulen(sym) < 6) sym += ' ';
      std::string title = osl::get(r, "title").is_string() ? osl::get(r, "title").get<std::string>() : std::string();
      std::cout << "  " << nh::fmt("%.3f", osl::fv(r["p_run"])) << " " << sym << " " << nh::repr(osl::get(r, "rating")) << "/"
                << nh::repr(osl::get(r, "rule")) << " " << nh::head(title, 80) << std::endl;
    }
  }
  if(!csv_dir.empty()) std::cout << osl::export_csv(out, csv_dir) << std::endl;
  return failed ? 1 : 0;
}
