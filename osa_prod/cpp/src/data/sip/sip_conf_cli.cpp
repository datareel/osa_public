// SPDX-License-Identifier: GPL-3.0-or-later
// sip_conf_cli.cpp: `osa_services sip outcomes | seed-outcomes | confidence | validate | session_scores`
// (docs/sip_confidence.md). Writes the outcome store under $OSA_PROD_DATA/var/sip/outcomes and the page files under the
// output root (--data, else output_root.h: the staging root until the takeover hands the old OSA's data folder over);
// the old OSA's data is refused as a target until then.
#include "sip_conf_cli.h"

#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <memory>
#include <set>
#include <sstream>
#include <unistd.h>

#include "output_root.h"
#include "repo_dir.h"
#include "sip_confidence.h"
#include "sip_plan_settings.h"
#include "sip_validation.h"
#include "trade_memory.h"

namespace fs = std::filesystem;

namespace osa::sipconf {

namespace {
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
bool under(const std::string &a, const std::string &b) {
  if(a.empty() || b.empty()) return false;
  std::error_code ec;
  fs::path pa = fs::weakly_canonical(fs::absolute(a), ec), pb = fs::weakly_canonical(fs::absolute(b), ec);
  auto ia = pa.begin(), ib = pb.begin();
  for(; ib != pb.end(); ++ia, ++ib) {
    if(ib->empty()) continue;
    if(ia == pa.end() || *ia != *ib) return false;
  }
  return true;
}
bool is_old_osa(const std::string &p) { return under(p, env("OSA_DATA")) || under(p, env("HOME") + "/osa_data"); }
std::string stamp_text(Ts now) {
  cal::EtTime e = cal::to_et(now);
  char b[32];
  snprintf(b, sizeof(b), "%s %02d:%02d:%02d", cal::iso(e.date).c_str(), e.minute / 60, e.minute % 60, e.second);
  return b;
}
cal::Date prev_trading_day(cal::Date d) {
  do d = cal::civil_from_days(cal::days_from_civil(d) - 1);
  while(!cal::is_trading_day(d));
  return d;
}
int usage() {
  std::cerr << "usage: osa_services sip outcomes [--day D] [--now UTC] [--data DIR] [--bars DIR] [--out DIR]\n"
               "       osa_services sip seed-outcomes [--osa-data DIR] [--out DIR]\n"
               "       osa_services sip confidence [--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now UTC]\n"
               "       osa_services sip validate [--close] [--day D] [...]        outcomes of the day, its validation pages, then the confidence files\n"
               "       osa_services sip session_scores [--day D] [...]            outcomes of today (+3 days), then the session scores\n"
               "       osa_services sip confidence-compare [--osa-data DIR]        the old OSA's recorded scores vs osa_prod's (writes nothing)\n"
               "       (docs/sip_confidence.md)\n";
  return 64;
}

struct Ctx {
  std::string prod_root, data, outcomes, bars_dir, osa;
  Ts now = 0;
  int lookback = 0, min_samples = MIN_SAMPLE, own_min = OWN_MIN;
};

// A437: with the one-entry plans (etc/sip_plan.json legacy_columns false) a pick is scored as the cores trade it
bool one_entry_plans(const Ctx &c) {
  SipPlanSettings ps;
  std::string why;
  if(load_sip_plan_settings(c.prod_root, repo_dir(), ps, why)) return !ps.legacy_columns;
  std::cerr << "osa_services sip: " << why << ": scored with the old OSA's two entries\n";
  return false;
}

std::unique_ptr<MarketSource> bar_source(const Ctx &c) {
  std::unique_ptr<MarketSource> src;
  if(!c.bars_dir.empty()) src.reset(new FixtureSource(c.bars_dir));
  else if(!c.osa.empty()) src.reset(new OsaFileSource(c.osa, ""));
  else std::cerr << "osa_services sip: no bars: set $OSA_DATA (the old OSA's bar cache, read only) or --bars DIR\n";
  return src;
}

// the day validation pages (sip_validation.h), once the day's regular session is final
int validation_pages(const Ctx &c, const cal::Date &day, J &report) {
  if(session_state(day, "regular", c.now) != "ended") {
    report["validation"] = J{{"day", cal::iso(day)}, {"status", "the regular session is not over"}, {"files", J::array()}};
    return 0;
  }
  std::unique_ptr<MarketSource> src = bar_source(c);
  if(!src) return 2;
  ValidationDay v = validation_day(c.data, *src, day, 1000, one_entry_plans(c));
  bool pub = public_fragments_on();
  auto files = write_validation_files(c.data, v, stamp_text(c.now), pub);
  report["validation"] = J{{"day", v.day}, {"list", v.have_list}, {"rows", v.rows.size()}, {"missing", v.missing}, {"files", files}};
  bool none = v.rows.empty() && v.missing.empty();   // no list or no picks: nothing to write (the old OSA's case too)
  return none || files.size() == (pub ? 7u : 5u) ? 0 : 1;
}

int replay(const Ctx &c, const cal::Date &day, J &report) {
  std::unique_ptr<MarketSource> src = bar_source(c);
  if(!src) return 2;
  std::string dir = c.outcomes + "/days";
  DayOutcomes have;
  read_day(dir, cal::iso(day), have);
  DayOutcomes d = replay_day(c.data, *src, day, c.now, have, 1000, 60, one_entry_plans(c));
  std::string why;
  if(!write_day(dir, d, &why)) {
    std::cerr << "osa_services sip: " << why << "\n";
    return 1;
  }
  J s = J::object();
  for(auto &kv : d.sessions) s[kv.first] = J{{"status", kv.second.status}, {"picks", kv.second.picks}, {"records", kv.second.records.size()}};
  report[d.day] = s;
  return 0;
}

int confidence(const Ctx &c, J &report) {
  auto own = read_days(c.outcomes + "/days"), seed = read_days(c.outcomes + "/seed");
  Pool pool = build_pool(own, seed, c.own_min);
  std::vector<PickIn> picks = picks_from_csv(read_csv_file(c.data + "/screeners/sip/reports/sip_daytrade_top10.csv"));
  std::vector<TraderTrade> trader;
  if(!c.prod_root.empty()) {
    std::vector<std::string> notes;
    auto mem = open_trade_memory(c.prod_root, false, &notes);
    for(const TradeRecord &t : mem->records())
      if(t.model == "sip_rules") trader.push_back({t.setup, t.r_mult, t.pnl});
  }
  ConfOptions o;
  o.lookback = c.lookback;
  o.min_samples = c.min_samples;
  o.generated = stamp_text(c.now);
  J model = build_confidence(pool, picks, trader, o);
  auto files = write_confidence_files(c.data, model, o.generated);
  // the website's status page stamp (epoch seconds, written after the data, as the old OSA's osa_sip_validate.sh)
  if(files.size() == 3 && atomic_write(c.data + "/all_stocks/osa_sip_validate_last_update.txt", std::to_string(c.now) + "\n"))
    files.push_back("all_stocks/osa_sip_validate_last_update.txt");
  report["confidence"] = model["confidence"];
  report["source"] = model["source"];
  report["own_taken"] = model["own_taken"];
  report["picks"] = model["picks"].size();
  report["files"] = files;
  return files.size() == 4 ? 0 : 1;
}

int session_scores(const Ctx &c, J &report) {
  auto own = read_days(c.outcomes + "/days"), seed = read_days(c.outcomes + "/seed");
  std::string gen = stamp_text(c.now);
  J store = build_session_scores(own, seed, gen.substr(0, 16));
  auto files = write_session_score_files(c.data, store, gen);
  if(files.size() == 4 && atomic_write(c.data + "/all_stocks/osa_sip_session_scores_last_update.txt", std::to_string(c.now) + "\n"))
    files.push_back("all_stocks/osa_sip_session_scores_last_update.txt");
  report["days"] = store["days"].size();
  report["files"] = files;
  return files.size() == 5 ? 0 : 1;
}

// ---- confidence-compare: the old OSA's recorded confidence and session scores against osa_prod's, in memory (writes nothing)
std::string f1(const J &v, int n = 1) {
  if(!v.is_number()) return "-";
  char b[32];
  snprintf(b, sizeof(b), "%.*f", n, v.get<double>());
  return b;
}
std::string pc(const J &v) {
  if(!v.is_number()) return "-";
  char b[32];
  snprintf(b, sizeof(b), "%.1f%%", 100 * v.get<double>());
  return b;
}

int compare(const std::string &osa, Ts now) {
  std::string tmp = (fs::temp_directory_path() / ("osa_conf_compare_" + std::to_string(::getpid()))).string();
  SeedReport rep = seed_from_old_osa(osa, tmp);   // into a scratch folder (the old OSA's files only read)
  auto seed = read_days(tmp);
  fs::remove_all(tmp);
  std::ostringstream o;
  o << "## Seed\n\nlearning records " << rep.learning << " (setup joined " << rep.with_setup << ", entry joined " << rep.with_entry
    << "), session-score trades " << rep.session_trades << ", days " << rep.days_written << "\n\n";
  // 1. today's model: osa_prod on the seed against the old OSA's recorded sip_confidence.json
  J rec;
  read_json(osa + "/screeners/sip/validation/sip_confidence.json", rec);
  Pool pool = build_pool({}, seed);
  ConfOptions co;
  J m = build_confidence(pool, {}, {}, co);
  o << "## 1. Today's confidence level: the old OSA recorded vs osa_prod on the seed\n\n| | the old OSA | osa_prod |\n|---|---|---|\n";
  o << "| score | " << f1(rec["confidence"]["score"]) << " | " << f1(m["confidence"]["score"]) << " |\n";
  o << "| label | " << rec["confidence"].value("label", "") << " | " << m["confidence"].value("label", "") << " |\n";
  for(const char *k : {"picks", "taken", "wins"})
    o << "| " << k << " | " << rec["overall"].value(k, 0) << " | " << m["overall"].value(k, 0) << " |\n";
  for(const char *k : {"win_rate", "expectancy", "avg_win", "avg_loss"})
    o << "| " << k << " | " << pc(rec["overall"][k]) << " | " << pc(m["overall"][k]) << " |\n";
  o << "| days | " << rec.value("days", 0) << " | " << m.value("days", 0) << " |\n";
  o << "| avg R (new) | - | " << f1(m["overall"]["avg_r"], 2) << " (" << m["overall"]["r_trades"] << " trades) |\n";
  o << "| hit target / stop / flat (new) | - | " << pc(m["overall"]["target_rate"]) << " / " << pc(m["overall"]["stop_rate"]) << " / "
    << pc(m["overall"]["flat_rate"]) << " |\n\n";
  o << "Calibration bands (win rate, the old OSA / osa_prod): ";
  for(size_t i = 0; i < rec["calibration"].size() && i < m["calibration"].size(); i++)
    o << rec["calibration"][i].value("band", "") << " " << pc(rec["calibration"][i]["win_rate"]) << " / " << pc(m["calibration"][i]["win_rate"]) << "; ";
  o << "\n\n";
  // 2. the level as the old OSA showed it after each day (records up to that day) and osa_prod's per-pick confidence for the
  //    next day's picks from the records before it (no look-ahead), against what the picks did
  o << "## 2. Day by day: the level after each day, and the per-pick confidence of that day's picks (from earlier days only)\n\n";
  o << "| day | level after the day | picks | taken | mean pick confidence | win rate of picks >= 60 | of picks < 60 | min-sample picks |\n|---|---|---|---|---|---|---|---|\n";
  std::vector<OutcomeRecord> all = pool.records;
  std::set<std::string> dayset;
  for(const OutcomeRecord &r : all) if(r.session == "regular") dayset.insert(r.day);
  long long hi_n = 0, hi_w = 0, lo_n = 0, lo_w = 0;
  std::map<std::string, std::pair<long long, long long>> by_conf;   // confidence band -> taken, wins
  for(const std::string &d : dayset) {
    Pool before, upto;
    for(const OutcomeRecord &r : all) {
      if(r.day < d) before.records.push_back(r);
      if(r.day <= d) upto.records.push_back(r);
    }
    std::vector<PickIn> picks;
    std::vector<const OutcomeRecord *> today;
    for(const OutcomeRecord &r : all)
      if(r.day == d && r.session == "regular") { picks.push_back({"regular", r.symbol, r.setup, r.rank, r.score}); today.push_back(&r); }
    J mb = build_confidence(before, picks, {}, co), mu = build_confidence(upto, {}, {}, co);
    double sum = 0;
    long long n = 0, taken = 0, hn = 0, hw = 0, ln = 0, lw = 0, mins = 0;
    for(size_t i = 0; i < today.size(); i++) {
      double c = mb["picks"][i]["confidence"].get<double>();
      sum += c;
      n++;
      if(mb["picks"][i]["min_sample"].get<bool>()) mins++;
      if(!today[i]->entered || !std::isfinite(today[i]->net_pct)) continue;
      taken++;
      bool win = today[i]->net_pct > WIN;
      (c >= 60 ? hn : ln)++;
      if(win) (c >= 60 ? hw : lw)++;
      std::string cb = c >= 80 ? "80+" : c >= 60 ? "60-80" : c >= 40 ? "40-60" : "0-40";
      by_conf[cb].first++;
      if(win) by_conf[cb].second++;
    }
    hi_n += hn; hi_w += hw; lo_n += ln; lo_w += lw;
    auto rate = [](long long w, long long k) { return k ? f1(J(100.0 * w / k), 0) + "% (" + std::to_string(k) + ")" : std::string("-"); };
    o << "| " << d << " | " << f1(mu["confidence"]["score"]) << " " << mu["confidence"].value("label", "") << " | " << n << " | " << taken << " | "
      << (n ? f1(J(sum / n)) : "-") << " | " << rate(hw, hn) << " | " << rate(lw, ln) << " | " << mins << " |\n";
  }
  auto rate = [](long long w, long long k) { return k ? f1(J(100.0 * w / k), 1) + "% of " + std::to_string(k) : std::string("-"); };
  o << "\nAll days: picks with confidence >= 60 won " << rate(hi_w, hi_n) << " taken; picks under 60 won " << rate(lo_w, lo_n) << ".\n\n";
  o << "| pick confidence | taken | win rate |\n|---|---|---|\n";
  for(auto &kv : by_conf) o << "| " << kv.first << " | " << kv.second.first << " | " << rate(kv.second.second, kv.second.first) << " |\n";
  // 3. osa_prod's own replay (1-minute bars from the old OSA's cache) of the old OSA's archived lists against the old OSA's records
  o << "\n## 3. osa_prod's own replay vs the old OSA's validation (regular session, the days with a 1-minute bar cache)\n\n";
  o << "| day | picks | both entered | same result | same Outcome | mean abs net diff (pts) | the old OSA taken / wins | osa_prod taken / wins |\n|---|---|---|---|---|---|---|---|\n";
  OsaFileSource src(osa, "");
  std::vector<DayOutcomes> own;
  std::error_code ec;
  long long tp = 0, tsame = 0;
  for(auto &e : fs::directory_iterator(osa + "/var/osa_sip/cache/bars1m", ec)) {
    cal::Date day;
    if(!cal::parse_date(e.path().filename().string(), day)) continue;
    std::string di = cal::iso(day);
    if(!dayset.count(di)) continue;
    DayOutcomes d = replay_day(osa, src, day, cal::from_et(cal::civil_from_days(cal::days_from_civil(day) + 1), 0), DayOutcomes());
    for(auto it = d.sessions.begin(); it != d.sessions.end();) it = it->first == "regular" ? std::next(it) : d.sessions.erase(it);
    own.push_back(d);
    std::map<std::string, const OutcomeRecord *> theirs;
    for(const OutcomeRecord &r : all) if(r.day == di && r.session == "regular") theirs[r.symbol] = &r;
    long long picks = 0, both = 0, same = 0, sameo = 0, ot = 0, ow = 0, vt = 0, vw = 0;
    double diff = 0;
    for(const OutcomeRecord &r : d.sessions["regular"].records) {
      auto it = theirs.find(r.symbol);
      if(it == theirs.end()) continue;
      const OutcomeRecord &t = *it->second;
      picks++;
      if(r.result == t.result) same++;
      if(r.outcome == t.outcome) sameo++;
      if(r.entered && t.entered && std::isfinite(r.net_pct) && std::isfinite(t.net_pct)) { both++; diff += std::fabs(r.net_pct - t.net_pct); }
      if(t.entered) { ot++; if(t.net_pct > WIN) ow++; }
      if(r.entered) { vt++; if(r.net_pct > WIN) vw++; }
    }
    tp += picks; tsame += same;
    o << "| " << di << " | " << picks << " | " << both << " | " << same << " | " << sameo << " | " << (both ? f1(J(100 * diff / both), 2) : "-")
      << " | " << ot << " / " << ow << " | " << vt << " / " << vw << " |\n";
  }
  o << "\nResult (target / stop / flat / no entry) agreement: " << tsame << " of " << tp << " picks.\n\n";
  // 4. session scores: osa_prod (seed + own replay of the cached days) against the old OSA's recorded scores
  J ours = build_session_scores(own, seed, "compare");
  J theirs;
  read_json(osa + "/screeners/sip/validation/sip_session_scores.json", theirs);
  o << "## 4. Session scores: the old OSA recorded vs osa_prod (seed; own replay on the cached days)\n\n| day | session | the old OSA | osa_prod | osa_prod source |\n|---|---|---|---|---|\n";
  long long equal = 0, cmp = 0;
  if(theirs.contains("days"))
    for(auto it = theirs["days"].begin(); it != theirs["days"].end(); ++it) {
      for(const char *ph : {"pre", "regular", "post"}) {
        J a = it.value()["sessions"].value(ph, J()), b = ours["days"].value(it.key(), J());
        b = b.is_object() ? b["sessions"].value(ph, J()) : J();
        if(!a.is_object() || a.value("status", "") != "final") continue;
        cmp++;
        bool eq = b.is_object() && a["score"] == b["score"];
        if(eq) equal++;
        if(!eq || (b.is_object() && renamed_source(b.value("source", "")) == "osa"))
          o << "| " << it.key() << " | " << ph << " | " << f1(a["score"]) << " | " << (b.is_object() ? f1(b["score"]) : "-") << " | "
            << (b.is_object() ? b.value("source", "") : "") << " |\n";
      }
    }
  o << "\nFinal sessions with the same score: " << equal << " of " << cmp << " (rows above: the differences and osa_prod's own replays).\n";
  (void)now;
  std::cout << o.str();
  return 0;
}
}  // namespace

bool is_conf_command(const std::string &cmd) {
  return cmd == "confidence-compare" || cmd == "outcomes" || cmd == "seed-outcomes" || cmd == "confidence" || cmd == "validate" || cmd == "session_scores";
}

int conf_main(const std::string &cmd, std::map<std::string, std::string> &opt) {
  Ctx c;
  c.prod_root = data_root();
  c.osa = opt.count("--osa-data") ? opt["--osa-data"] : env("OSA_DATA");
  c.now = opt.count("--now") ? (Ts)std::atoll(opt["--now"].c_str()) : (Ts)std::time(nullptr);
  if(opt.count("--lookback")) c.lookback = std::atoi(opt["--lookback"].c_str());
  if(opt.count("--min-samples")) c.min_samples = std::max(1, std::atoi(opt["--min-samples"].c_str()));
  if(opt.count("--own-min")) c.own_min = std::max(0, std::atoi(opt["--own-min"].c_str()));
  if(opt.count("--bars")) c.bars_dir = opt["--bars"];
  if(opt.count("--outcomes")) c.outcomes = opt["--outcomes"];
  else if(!c.prod_root.empty()) c.outcomes = outcomes_root(c.prod_root);
  if(opt.count("--data")) c.data = opt["--data"];
  else if(!c.prod_root.empty()) c.data = read_output_root(c.prod_root).root;   // staging until the takeover hands the root over
  if(c.outcomes.empty() || (c.data.empty() && cmd != "seed-outcomes")) {
    std::cerr << "osa_services sip: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  bool data_ok = output_allowed(c.prod_root, c.data, env("OSA_DATA")) && output_allowed(c.prod_root, c.data, env("HOME") + "/osa_data");
  if(is_old_osa(c.outcomes) || (cmd != "seed-outcomes" && cmd != "outcomes" && cmd != "confidence-compare" && !data_ok)) {
    std::cerr << "osa_services sip: refused: a target is the old OSA's data (osa_prod writes its own root only)\n";
    return 2;
  }
  J report = J::object();
  int rc = 0;
  cal::Date today = cal::to_et(c.now).date, day = today;
  if(opt.count("--day") && !cal::parse_date(opt["--day"], day)) return usage();
  if(cmd == "confidence-compare") {
    if(c.osa.empty()) return usage();
    return compare(c.osa, c.now);
  }
  if(cmd == "seed-outcomes") {
    if(c.osa.empty()) {
      std::cerr << "osa_services sip: seed-outcomes needs $OSA_DATA or --osa-data (the old OSA's data, read only)\n";
      return 2;
    }
    std::string out = opt.count("--out") ? opt["--out"] : c.outcomes + "/seed";
    if(is_old_osa(out)) return 2;
    report = seed_from_old_osa(c.osa, out).to_json();
  } else if(cmd == "outcomes") {
    J days = J::object();
    rc = replay(c, day, days);
    report["days"] = days;
  } else if(cmd == "confidence") {
    rc = confidence(c, report);
  } else if(cmd == "validate") {
    if(!opt.count("--day")) day = opt.count("--close") ? today : prev_trading_day(today);
    J days = J::object();
    rc = replay(c, day, days);
    report["days"] = days;
    if(rc == 0) rc = validation_pages(c, day, report);
    if(rc == 0) rc = confidence(c, report);
  } else if(cmd == "session_scores") {
    J days = J::object();
    std::vector<cal::Date> list;
    if(opt.count("--day")) list.push_back(day);
    else {
      for(cal::Date d = today; list.size() < 4; d = cal::civil_from_days(cal::days_from_civil(d) - 1))
        if(cal::is_trading_day(d)) list.insert(list.begin(), d);
    }
    for(const cal::Date &d : list)
      if((rc = replay(c, d, days)) != 0) break;
    report["days"] = days;
    if(rc == 0) rc = session_scores(c, report);
  } else return usage();
  std::cout << report.dump(1) << "\n";
  return rc;
}

}  // namespace osa::sipconf
