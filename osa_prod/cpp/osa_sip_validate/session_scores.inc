// session_scores.inc: the session scores in C++ (osa_public python/osa_sip/osa_sip/session_scores.py, the
// pipeline.run_session_scores writer and report_validation.render_session_scores; the Python stays the development
// version and the reference). Included by osa_sip_validate.cpp (it uses the program's bars, lists, simulate and pages).
//
// Each session of a trading day (night, pre, regular, post) trades its own list; every pick is replayed with simulate
// on that session's own 5 minute bars at the fixed share size. A running session is scored on the bars so far ("live");
// an ended one is final and frozen. validation/sip_session_scores.json keeps the last 30 trading days.

namespace ss {

static const int HISTORY_DAYS = 30, SHOWN_DAYS = 10, SETTLE_MIN = 5;
static const char *SCORES_JSON = "sip_session_scores.json";
static const char *PHASES[] = {"night", "pre", "regular", "post"};
static const char *SESSIONS_TITLE = "Session scores";
static const char *SESSIONS_DESCRIPTION = "How the day trade lists did in the pre-market, the day session and after hours, "
                                          "and combined, updated through the day";

static std::string label_of(const std::string &p) {
  if(p == "night") return "Overnight";
  if(p == "pre") return "Pre-market";
  if(p == "regular") return "Day";
  return "After-hours";
}
static std::pair<int, int> window(const std::string &p) {
  if(p == "night" || p == "pre") return {240, 570};
  int close = day_close_minute();                  // 960, or the early close
  if(p == "regular") return {570, close};
  return {close, close + 240};
}
static std::pair<int, int> list_window(const std::string &p) { return p == "night" ? std::make_pair(-240, 240) : window(p); }

// naive US Eastern seconds (day number * 86400 + seconds into the day)
static int64_t at(int64_t day, int minute) { return day * 86400 + (int64_t)minute * 60; }
static int64_t clock_secs(const Clock &c) { return osafetch::dnum(c.y, c.mo, c.d) * 86400 + c.H * 3600 + c.M * 60 + c.S; }
static std::string hm(int64_t secs) { int64_t s = ((secs % 86400) + 86400) % 86400; char b[8]; snprintf(b, sizeof(b), "%02d:%02d", (int)(s / 3600), (int)(s / 60 % 60)); return b; }
static std::string stamp_text(const Clock &c) { return fmt_clock(c, "%04d-%02d-%02d %02d:%02d"); }

// CPython 3.12 sum() of floats (Neumaier, the compensation added last)
static double py_sum(const std::vector<double> &v) {
  if(v.empty()) return 0.0;
  double f = 0.0 + v[0], c = 0.0;
  for(size_t i = 1; i < v.size(); ++i) {
    double x = v[i], t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x; else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return f;
}

static bool falsy_num(const json &v) { return v.is_null() || (v.is_boolean() && !v.get<bool>()) || (v.is_number() && v.get<double>() == 0); }
static long long or0(const json &v) { return falsy_num(v) || !v.is_number() ? 0 : v.get<long long>(); }

static json session_score(const std::vector<json> &trades) {
  std::vector<double> nets;
  long long wins = 0, t1 = 0;
  for(auto &t : trades) {
    if(!truthy(get(t, "Entered")) || get(t, "Net_Pct").is_null()) continue;
    double n = get(t, "Net_Pct").get<double>();
    nets.push_back(n);
    if(n > WIN) wins++;
    if(or0(get(t, "Targets_Hit")) >= 1) t1++;
  }
  if(nets.empty()) return nullptr;
  double k = (double)nets.size(), wr = (double)wins / k, avg = py_sum(nets) / k, t1r = (double)t1 / k;
  double score = 55 * std::min(wr / 0.60, 1.0) + 30 * std::max(0.0, std::min(avg / 0.015, 1.0)) + 15 * std::min(t1r / 0.60, 1.0);
  return nextday::py_round(std::max(0.0, std::min(100.0, score)), 1);
}

// summarize: put into o (its keys keep their places)
static void summarize(json &o, const std::vector<json> &trades, long long picks) {
  std::vector<double> nets, dollars;
  long long wins = 0;
  for(auto &t : trades) {
    if(!truthy(get(t, "Entered")) || get(t, "Net_Pct").is_null()) continue;
    double n = get(t, "Net_Pct").get<double>();
    nets.push_back(n);
    if(n > WIN) wins++;
    const json &d = get(t, "Net_Dollars");
    if(!falsy_num(d)) dollars.push_back(d.get<double>());       // `t.get('Net_Dollars') or 0`
  }
  o["picks"] = picks;
  o["taken"] = (long long)nets.size();
  o["wins"] = wins;
  o["win_rate"] = nets.empty() ? json(nullptr) : json(nextday::py_round((double)wins / (double)nets.size(), 4));
  o["avg_result"] = nets.empty() ? json(nullptr) : json(nextday::py_round(py_sum(nets) / (double)nets.size(), 4));
  o["net_dollars"] = dollars.empty() ? json(0) : json(nextday::py_round(py_sum(dollars), 2));
  o["score"] = session_score(trades);
}

static std::string session_state(int64_t day, const std::string &phase, int64_t now) {
  auto w = window(phase);
  int start = phase == "night" ? list_window("night").first : w.first;
  if(now < at(day, start)) return "waiting";
  if(now < at(day, w.second) + SETTLE_MIN * 60) return "live";
  return "ended";
}

static int64_t stamp_secs(const std::string &s14) {   // YYYYmmddHHMMSS
  return osafetch::dnum(std::stoi(s14.substr(0, 4)), std::stoi(s14.substr(4, 2)), std::stoi(s14.substr(6, 2))) * 86400 +
         std::stoi(s14.substr(8, 2)) * 3600 + std::stoi(s14.substr(10, 2)) * 60 + std::stoi(s14.substr(12, 2));
}

// find_session_list: (the replay's start, picks) or false
static bool find_session_list(int64_t day, const std::string &phase, int64_t &since, std::vector<Row> &picks) {
  auto lw = list_window(phase);
  if(phase == "regular") {
    O.day = day;
    std::vector<Row> p;
    if(find_list_for_day(p) && !p.empty()) { since = at(day, lw.first); picks = p; return true; }
    return false;
  }
  std::regex pattern("sip_daytrade_top10_" + phase + "_\\d{8}_\\d{6}\\.csv");
  std::string di = iso_day(day);
  for(auto &lf : archived_lists(day, pattern, phase == "night" ? 1 : 0)) {
    int64_t stamp = stamp_secs(lf.stamp);
    if(!(at(day, lw.first) <= stamp && stamp < at(day, lw.second))) continue;
    Frame f;
    try { f = read_frame(read_text(lf.path), "Ticker"); } catch(const std::exception &) { continue; }
    if(f.rows.empty() || !has_col(f, "Ticker")) continue;
    std::vector<Row> rows;
    if(has_col(f, "Session_Day")) { for(auto &r : f.rows) if(day_str(get(r, "Session_Day")).substr(0, 10) == di) rows.push_back(r); }
    else rows = f.rows;
    if(!rows.empty()) { since = stamp; picks = rows; return true; }
  }
  return false;
}

// validate.session_bars: the day's bars from start_minute up to end_minute, in order
static std::vector<Bar> session_bars(const Answer &a, int64_t day, int first, int end) {
  std::vector<Bar> out;
  for(auto &b : a.bars) { int64_t d; int m; et_of(b.t, d, m); if(d == day && m >= first && m < end) out.push_back(b); }
  std::stable_sort(out.begin(), out.end(), [](const Bar &x, const Bar &y) { return x.t < y.t; });
  return out;
}
static int64_t naive_secs(int64_t t) { struct tm l; time_t x = (time_t)t; localtime_r(&x, &l); return osafetch::dnum(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday) * 86400 + l.tm_hour * 3600 + l.tm_min * 60 + l.tm_sec; }

struct Pending { std::string phase, state; int64_t since = 0; std::vector<Row> picks; bool have = false; };

static json waiting_entry(const std::string &phase, const std::string &updated) {
  json e = json::object();
  e["phase"] = phase; e["label"] = label_of(phase); e["status"] = "waiting"; e["list_time"] = nullptr; e["updated"] = updated;
  e["trades"] = json::array(); e["missing"] = json::array();
  summarize(e, {}, 0);
  return e;
}

static json replay_session(int64_t day, const Pending &p, int64_t now, const std::string &updated, std::map<std::string, Answer> &bars) {
  json entry = waiting_entry(p.phase, updated);
  if(p.state == "waiting") return entry;
  if(!p.have) {
    entry["status"] = p.state == "ended" ? "no list" : "live";
    if(p.state == "ended") entry["final"] = true;
    return entry;
  }
  auto w = window(p.phase);
  entry["list_time"] = hm(p.since);
  int64_t since_day = p.since >= 0 ? p.since / 86400 : (p.since - 86399) / 86400;
  int sm = (int)((p.since - since_day * 86400) / 60), ssec = (int)((p.since - since_day * 86400) % 60);
  int first = since_day < day ? w.first : std::max(w.first, sm + (ssec ? 1 : 0));
  std::vector<json> trades;
  for(auto &pick : p.picks) {
    std::string symbol = day_str(get(pick, "Ticker"));
    std::vector<Bar> sb = session_bars(bars[symbol], day, first, w.second);
    if(p.state == "live") {
      std::vector<Bar> keep;
      for(auto &b : sb) if(naive_secs(b.t) + 300 <= now) keep.push_back(b);
      sb = keep;
    }
    if(sb.empty()) {
      if(p.state == "ended") entry["missing"].push_back(symbol);
      continue;
    }
    json sim = simulate(pick, sb, O.shares);
    auto oc = classify(sim);
    std::string why = oc.second;
    if(p.state == "live" && sim["Entered"].get<bool>() && !sim["Stopped"].get<bool>() && sim["Exit_Reason"].get<std::string>().rfind("hit ", 0) != 0)
      why += " (open, marked at the last price)";
    json t = json::object();
    t["Rank"] = get(pick, "DT_Rank"); t["Ticker"] = symbol; t["Outcome"] = oc.first; t["Why"] = why;
    t["Entered"] = sim["Entered"]; t["Net_Pct"] = sim["Net_Pct"]; t["Net_Dollars"] = sim["Net_Dollars"];
    t["Targets_Hit"] = sim["Targets_Hit"]; t["Stopped"] = sim["Stopped"];
    trades.push_back(t);
  }
  summarize(entry, trades, (long long)p.picks.size());
  entry["trades"] = json::array();
  for(auto &t : trades) entry["trades"].push_back(t);
  entry["status"] = p.state == "ended" ? "final" : "live";
  if(p.state == "ended") entry["final"] = true;
  return entry;
}

static json combined(const json &sessions) {
  std::vector<json> trades;
  long long picks = 0, scored = 0;
  bool all_final = true, any_live = false;
  for(auto it = sessions.begin(); it != sessions.end(); ++it) {
    if(it.key() != "pre" && it.key() != "regular" && it.key() != "post") continue;
    const json &s = it.value();
    for(auto &t : siprun::get(s, "trades").is_array() ? s["trades"] : json::array()) trades.push_back(t);
    picks += or0(get(s, "picks"));
    if(!truthy(get(s, "final"))) all_final = false;
    std::string st = get(s, "status").is_string() ? s["status"].get<std::string>() : "";
    if(st == "live" || st == "final") any_live = true;
    if(!get(s, "score").is_null()) scored++;
  }
  json out = json::object();
  out["phase"] = "day"; out["label"] = "Combined";
  summarize(out, trades, picks);
  out["status"] = all_final ? "final" : any_live ? "live" : "waiting";
  out["sessions_scored"] = scored;
  return out;
}

static json load() {
  try {
    json d = parse_py_json(read_text(validation() / SCORES_JSON));
    if(d.is_object() && d.contains("days") && d["days"].is_object()) return d;
  } catch(const std::exception &) {}
  json d = json::object();
  d["days"] = json::object();
  return d;
}

static int weekday(int64_t d) { return (int)(((d + 3) % 7 + 7) % 7); }       // Monday 0

static json update(const Clock &nowc, const std::vector<int64_t> &given, int catch_up = 3) {
  int64_t now = clock_secs(nowc), today = osafetch::dnum(nowc.y, nowc.mo, nowc.d);
  std::string updated = stamp_text(nowc);
  json store = load();
  std::vector<int64_t> days = given;
  if(days.empty()) {
    for(int64_t d = today; (int)days.size() < catch_up + 1; d--) if(weekday(d) < 5) days.push_back(d);
    std::sort(days.begin(), days.end());
  }
  for(int64_t day : days) {
    if(cancel_requested()) throw Cancelled("stop requested (session scores)");
    std::string key = iso_day(day);
    json record = truthy(get(store["days"], key)) ? store["days"][key] : json::object({{"day", key}, {"sessions", json::object()}});
    if(!record.contains("sessions")) record["sessions"] = json::object();
    json &sessions = record["sessions"];
    // the lists first, then one bars request for every pick of the day (provider.history_day, cached by symbol)
    std::vector<Pending> todo;
    std::vector<std::string> symbols;
    std::set<std::string> seen;
    for(const char *ph : PHASES) {
      std::string phase = ph;
      if(sessions.contains(phase) && truthy(get(sessions[phase], "final"))) continue;
      Pending p;
      p.phase = phase;
      p.state = session_state(day, phase, now);
      if(p.state != "waiting") p.have = find_session_list(day, phase, p.since, p.picks);
      if(p.have) for(auto &r : p.picks) { std::string s = day_str(get(r, "Ticker")); if(seen.insert(s).second) symbols.push_back(s); }
      todo.push_back(p);
    }
    std::map<std::string, Answer> bars;
    if(!symbols.empty()) {
      O.day = day;
      try { bars = day_bars(symbols); }
      catch(const std::exception &e) { logline("WARNING", "no intraday bars for " + key + ": " + e.what()); }
      for(auto &kv : bars) if(kv.second.error) { logline("WARNING", kv.first + ": no intraday bars for " + key + ": " + kv.second.why); kv.second.bars.clear(); }
    }
    for(auto &p : todo) {
      json s = replay_session(day, p, now, updated, bars);
      sessions[p.phase] = s;
      char b[256];
      snprintf(b, sizeof(b), "%s %-11s %-8s %s picks, %s taken, score %s", key.c_str(), s["label"].get<std::string>().c_str(),
               s["status"].get<std::string>().c_str(), siprun::py_obj_str(s["picks"]).c_str(), siprun::py_obj_str(s["taken"]).c_str(),
               s["score"].is_null() ? "n/a" : siprun::py_obj_str(s["score"]).c_str());
      logline("INFO", b);
    }
    json comb = combined(sessions);
    record["combined"] = comb;              // (an ordered_json insert can move `sessions`: not used after this)
    record["updated"] = updated;
    bool holiday = true;
    const json &sess = record["sessions"];
    for(auto it = sess.begin(); it != sess.end(); ++it) if(get(it.value(), "status") != json("no list")) holiday = false;
    if(holiday) { store["days"].erase(key); continue; }
    store["days"][key] = record;
  }
  std::vector<std::string> keys;
  for(auto it = store["days"].begin(); it != store["days"].end(); ++it) keys.push_back(it.key());
  std::sort(keys.rbegin(), keys.rend());
  if(keys.size() > (size_t)HISTORY_DAYS) keys.resize(HISTORY_DAYS);
  json kept = json::object();
  for(auto &k : keys) kept[k] = store["days"][k];
  store["days"] = kept;
  store["updated"] = updated;
  store["shares"] = O.shares;
  return store;
}

static json history(const json &store, int count = SHOWN_DAYS) {
  std::vector<std::string> days;
  for(auto it = store["days"].begin(); it != store["days"].end(); ++it) days.push_back(it.key());
  std::sort(days.rbegin(), days.rend());
  if(days.size() > (size_t)count) days.resize(count);
  json out = json::object();
  for(std::string phase : {"night", "pre", "regular", "post", "day"}) {
    std::vector<double> scores;
    long long taken = 0;
    for(auto &d : days) {
      const json &rec = store["days"][d];
      json s = phase == "day" ? get(rec, "combined") : get(get(rec, "sessions"), phase);
      if(truthy(s) && get(s, "status") == json("final") && !get(s, "score").is_null()) {
        scores.push_back(s["score"].get<double>());
        taken += or0(get(s, "taken"));
      }
    }
    json o = json::object();
    o["avg_score"] = scores.empty() ? json(nullptr) : json(nextday::py_round(py_sum(scores) / (double)scores.size(), 1));
    o["days"] = (long long)scores.size();
    o["taken"] = taken;
    out[phase] = o;
  }
  return out;
}

// ---- report_validation.render_session_scores
static std::string intstr(const json &v) { return siprun::py_obj_str(v); }
static std::string plural(long long n, const char *w) { return std::to_string(n) + " " + w + (n == 1 ? "" : "s"); }

static std::string score_card(const json &s, long long shares, bool pub) {
  std::string status = get(s, "status").is_string() ? s["status"].get<std::string>() : "";
  std::string label, cls;
  if(status == "final") { label = "Final"; cls = "osa-buy"; }
  else if(status == "live") { label = "Live"; cls = "osa-warn"; }
  else if(status == "waiting") { label = "Not started"; }
  else if(status == "no list") { label = "No list"; }
  else label = status;
  opt score = siprun::num(get(s, "score"));
  std::string ring = !score ? "<div class=\"osa-ring\" style=\"--p:0\" title=\"Score 0-100\"><div><b>&ndash;</b><span>score</span></div></div>"
                            : "<div class=\"osa-ring\" style=\"--p:" + siprun::fmtf(*score, 0) + "\" title=\"Score 0-100\"><div><b>" +
                                  siprun::fmtf(*score, 0) + "</b><span>score</span></div></div>";
  std::string basis;
  if(status == "waiting") basis = "The session has not started yet.";
  else if(!truthy(get(s, "picks"))) basis = status == "no list" ? "No list was made for this session." : "No list for this session yet.";
  else if(!truthy(get(s, "taken"))) basis = intstr(s["picks"]) + " picks, none traded yet: no price dipped to its start position.";
  else basis = plural(s["wins"].get<long long>(), "win") + " in " + plural(s["taken"].get<long long>(), "trade") + " from " +
               plural(s["picks"].get<long long>(), "pick") + (status == "live" ? " (so far)" : "") + ".";
  std::string since = truthy(get(s, "list_time")) ? "<dt>List from</dt><dd style='white-space:nowrap'>" + siprun::esc(s["list_time"]) + " ET</dd>" : "";
  std::string lbl = s.contains("label") ? siprun::esc(s["label"]) : "";
  std::string wr = get(s, "win_rate").is_null() ? "&ndash;" : siprun::hpct(s["win_rate"], 0);
  std::string ar = get(s, "avg_result").is_null() ? "&ndash;" : siprun::hpct(s["avg_result"], 1, true);
  std::string net = pub ? "" : "<dt>Net, " + siprun::commas(std::to_string(shares)) + " sh</dt><dd>" +
                                   (truthy(get(s, "taken")) ? siprun::money(get(s, "net_dollars")) : std::string("&ndash;")) + "</dd>";
  return "<section class=\"osa-card\"><h2>" + lbl + " " + siprun::badge(json(label), cls.c_str()) + "</h2>\n"
         "<div style=\"display:flex;gap:16px;align-items:center;flex-wrap:wrap\">" + ring + "\n"
         "<p class=\"osa-small\" style=\"flex:1;min-width:140px\">" + siprun::esc_s(basis) + "</p></div>\n"
         "<dl class=\"osa-kv\">\n"
         "<dt>Picks / traded</dt><dd>" + std::to_string(or0(get(s, "picks"))) + " / " + std::to_string(or0(get(s, "taken"))) + "</dd>\n"
         "<dt>Win rate</dt><dd>" + wr + "</dd>\n"
         "<dt>Average result</dt><dd>" + ar + "</dd>\n" + net + "\n" + since + "</dl></section>";
}

static std::string render(const json &store, const json &averages, const std::string &generated, bool pub) {
  long long shares = truthy(get(store, "shares")) ? store["shares"].get<long long>() : 1000;
  std::vector<std::string> days;
  for(auto it = store["days"].begin(); it != store["days"].end(); ++it) days.push_back(it.key());
  std::sort(days.rbegin(), days.rend());
  if(days.empty()) {
    std::string body = std::string("<h2 id=\"session-scores\">") + siprun::esc_s(SESSIONS_TITLE) + "</h2>\n"
                       "<p class=\"osa-muted\">No session has been scored yet. The scores start with the first pre-market list of a trading day.</p>";
    return siprun::fragment("sessions", body);
  }
  const json &latest = store["days"][days[0]];
  json sessions = get(latest, "sessions").is_object() ? latest["sessions"] : json::object();
  std::string cards;
  for(const char *p : PHASES) if(sessions.contains(p)) cards += score_card(sessions[p], shares, pub);
  cards += score_card(get(latest, "combined").is_object() ? latest["combined"] : json::object(), shares, pub);
  auto cell = [](const json &s, json &score, std::string &traded) {
    score = nullptr; traded = "";
    if(!truthy(s)) return;
    if(get(s, "status") == json("waiting")) { traded = "not started"; return; }
    traded = truthy(get(s, "picks")) ? std::to_string(or0(get(s, "taken"))) + " of " + std::to_string(or0(get(s, "picks"))) : "no list";
    if(get(s, "status") == json("live")) traded += " (live)";
    score = get(s, "score");
  };
  std::vector<Row> rows;
  for(size_t i = 0; i < days.size() && i < 10; i++) {
    const json &rec = store["days"][days[i]];
    json row = json::object();
    row["Day"] = days[i];
    for(std::string key : {"night", "pre", "regular", "post", "day"}) {
      json s = key == "day" ? get(rec, "combined") : get(get(rec, "sessions"), key);
      json sc; std::string tr;
      cell(s, sc, tr);
      row[key + "_score"] = sc;
      row[key + "_trades"] = tr;
    }
    rows.push_back(row);
  }
  std::vector<siprun::Col3> cols = {{"Day", "Day", "date"}};
  static const std::vector<std::pair<std::string, std::string>> LABELS = {
      {"night", "Overnight"}, {"pre", "Pre-market"}, {"regular", "Day"}, {"post", "After-hours"}, {"day", "Combined"}};
  for(auto &kl : LABELS) { cols.push_back({kl.first + "_score", kl.second, "score"}); cols.push_back({kl.first + "_trades", "Traded", "text"}); }
  std::string avg;
  for(auto &kl : LABELS) {
    json a = get(averages, kl.first);
    if(truthy(a) && !get(a, "avg_score").is_null())
      avg += "<dt>" + siprun::esc_s(kl.second) + "</dt><dd>" + siprun::fmtf(a["avg_score"].get<double>(), 0) + " over " + intstr(a["days"]) +
             " day(s), " + intstr(a["taken"]) + " trades</dd>";
    else avg += "<dt>" + siprun::esc_s(kl.second) + "</dt><dd>&ndash;</dd>";
  }
  std::string body = std::string("<h2 id=\"session-scores\">") + siprun::esc_s(SESSIONS_TITLE) + " &mdash; " + siprun::esc_s(days[0]) + "</h2>\n"
    "<p class=\"osa-sub\">How each session's day trade list is doing, replayed to the plan on that session's own 5 minute\n"
    "bars at a fixed " + siprun::commas(std::to_string(shares)) + " shares a pick. Updated every hour; a session's score is final once the session has ended\n"
    "and does not change after that. Updated " + siprun::esc_s(generated) + "</p>\n"
    "<div class=\"osa-grid\" style=\"grid-template-columns:repeat(auto-fit,minmax(230px,1fr))\">" + cards + "</div>\n"
    "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Last " + std::to_string(std::min<size_t>(days.size(), 10)) + " trading day(s)</h2>\n" +
    siprun::sortable_table("osa-sess-hist", cols, rows, "Day", true, false, "No days scored yet.") + "\n"
    "<h2 style=\"margin-top:16px\">Average final score</h2>\n"
    "<p class=\"osa-small\">Over the days shown, final sessions only, so one bad session is seen next to the others.</p>\n"
    "<dl class=\"osa-kv\" style=\"max-width:520px\">" + avg + "</dl></section>\n"
    "<p class=\"osa-note\">Each score is 0-100: up to 55 for the win rate (60% or better scores full), up to 30 for the average\n"
    "result per trade (+1.5% or better), up to 15 for how often a trade reached Target 1 (60% or better). The combined\n"
    "score pools every trade of the day, so a session with more trades counts for more. The pre-market and after-hours\n"
    "lists are replayed from the time their first list of the session was made, the day list from the 9:30 open; a live\n"
    "session marks any open position at the last price. Few trades make a score shaky: read it with the trade count next\n"
    "to it. An estimate from past bars with no fees or slippage, not financial advice.</p>\n" + siprun::TABLE_SCRIPT;
  return siprun::fragment("sessions", body);
}

// pipeline.run_session_scores: score, then the JSON, the fragment (and its public copy) and the page
static int run(const std::string &which) {
  std::vector<int64_t> days;
  if(which != "today") days.push_back(parse_day(which));
  std::string generated = fmt_clock(O.now, "%04d-%02d-%02d %02d:%02d:%02d");
  for(fs::path p : {O.data / "logs", reports(), reports() / "archive", reports() / "charts", reports() / "archive" / "charts",
                    O.data / "screeners" / "sip" / "quotes", O.data / "screeners" / "sip" / "watchlists" / "archive",
                    O.data / "screeners" / "sip" / "css", validation() / "archive", O.data / "data" / "market_data"})
    fs::create_directories(p);                // paths.create()
  write_css();
  json store = update(O.now, days);
  json averages = history(store);
  store["averages"] = averages;
  atomic_write(validation() / SCORES_JSON, dumps(store, 2));
  std::string frag = render(store, averages, generated, false);
  atomic_write(validation() / "sip_session_scores.inc.html", frag);
  if(public_enabled()) atomic_write(validation() / "sip_session_scores_public.inc.html", render(store, averages, generated, true));
  atomic_write(validation() / "sip_session_scores.html",
               siprun::standalone_page(SESSIONS_TITLE, frag, std::string("../css/") + siprun::CSS_FILE, SESSIONS_DESCRIPTION));
  logline("INFO", "session scores: " + std::to_string(store["days"].size()) + " day(s) on file");
  if(!O.record.empty()) {
    fs::create_directories(O.record);
    for(auto &kv : g_recorded) { std::ofstream f(O.record / kv.first, std::ios::app | std::ios::binary); f << kv.second; }
  }
  return 0;
}

}  // namespace ss
