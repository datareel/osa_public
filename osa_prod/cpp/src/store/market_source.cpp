// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_source.h"

#include <cctype>
#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <map>
#include <filesystem>

namespace fs = std::filesystem;

namespace osa {

static Px jpx(const J &j, const char *k) {
  if(!j.contains(k) || !j[k].is_number()) return 0;
  return px(j[k].get<double>());
}

std::vector<Bar> parse_bars(const J &j) {
  std::vector<Bar> out;
  if(!j.is_array()) return out;
  for(const J &r : j) {
    if(!r.is_object() || !r.contains("t") || !r["t"].is_string()) continue;
    Bar b;
    if(!cal::parse_time(r["t"].get<std::string>(), b.t)) continue;
    b.o = jpx(r, "o");
    b.h = jpx(r, "h");
    b.l = jpx(r, "l");
    b.c = jpx(r, "c");
    b.v = r.contains("v") && r["v"].is_number() ? r["v"].get<std::int64_t>() : 0;
    if(b.o <= 0 || b.h <= 0 || b.l <= 0 || b.c <= 0 || b.l > b.h) continue;
    out.push_back(b);
  }
  std::stable_sort(out.begin(), out.end(), [](const Bar &a, const Bar &b) { return a.t < b.t; });
  out.erase(std::unique(out.begin(), out.end(), [](const Bar &a, const Bar &b) { return a.t == b.t; }), out.end());
  return out;
}

bool is_fund_name(const std::string &company) {
  std::string s = " ";
  for(char c : company) s += std::isalnum(static_cast<unsigned char>(c)) ? static_cast<char>(std::tolower(static_cast<unsigned char>(c))) : ' ';
  s += " ";
  for(const char *w : {" etf ", " etfs ", " etn ", " etns ", " proshares ", " direxion ", " ishares ", " spdr "})
    if(s.find(w) != std::string::npos) return true;
  return false;
}

PlanRow plan_row_from_json(const J &j) {
  PlanRow r;
  if(j.contains("time") && j["time"].is_string()) cal::parse_time(j["time"].get<std::string>(), r.time);
  r.symbol = j.value("ticker", "");
  if(j.contains("side") && j["side"].is_string() && j["side"].get<std::string>() == "short") r.side = Dir::Short;
  r.buy = jpx(j, "buy");
  r.add = jpx(j, "add");
  r.stop = jpx(j, "stop");
  r.t1 = jpx(j, "t1");
  r.t2 = jpx(j, "t2");
  if(j.contains("rr") && j["rr"].is_number()) r.reward_risk = j["rr"].get<double>();
  if(j.contains("score") && j["score"].is_number()) r.score = j["score"].get<double>();
  r.direction = j.contains("direction") && j["direction"].is_string() ? j["direction"].get<std::string>() : "";
  r.entry_style = j.contains("entry_style") && j["entry_style"].is_string() ? j["entry_style"].get<std::string>() : "";
  r.entry_state = j.contains("entry_state") && j["entry_state"].is_string() ? j["entry_state"].get<std::string>() : "";
  r.exit_plan = j.contains("exit_plan") && j["exit_plan"].is_string() ? j["exit_plan"].get<std::string>() : "";
  auto dnum = [&](const char *k) { return j.contains(k) && j[k].is_number() ? j[k].get<double>() : NAN; };
  r.reference_price = dnum("reference_price");
  r.atr_pct = dnum("atr_pct");
  r.atr14 = dnum("atr_14");
  r.resistance = dnum("resistance");
  r.session_high = dnum("session_high");
  r.toxicity = dnum("toxicity");
  r.toxicity_why = j.contains("toxicity_why") && j["toxicity_why"].is_string() ? j["toxicity_why"].get<std::string>() : "";
  r.fund = j.contains("fund") && j["fund"].is_boolean() && j["fund"].get<bool>();
  r.news_rating = j.contains("news_rating") && j["news_rating"].is_string() ? j["news_rating"].get<std::string>() : "";
  r.news_time = j.contains("news_time") && j["news_time"].is_string() ? j["news_time"].get<std::string>() : "";
  return r;
}

std::vector<std::string> FixtureSource::symbols(const cal::Date &) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(dir_) / "bars", ec))
    if(e.path().extension() == ".json") out.push_back(e.path().stem().string());
  std::sort(out.begin(), out.end());
  return out;
}

std::vector<Bar> FixtureSource::bars(const std::string &symbol, const cal::Date &day) {
  J j;
  if(!read_json((fs::path(dir_) / "bars" / (symbol + ".json")).string(), j)) return {};
  std::vector<Bar> all = parse_bars(j), out;
  for(const Bar &b : all)
    if(cal::to_et(b.t).date == day) out.push_back(b);
  return out;
}

std::vector<PlanRow> FixtureSource::plan(const cal::Date &day) {
  std::vector<PlanRow> out;
  for(const J &j : read_jsonl((fs::path(dir_) / "plan.jsonl").string())) {
    PlanRow r = plan_row_from_json(j);
    if(!r.symbol.empty() && r.time > 0 && cal::to_et(r.time).date == day) out.push_back(r);
  }
  std::stable_sort(out.begin(), out.end(), [](const PlanRow &a, const PlanRow &b) { return a.time < b.time; });
  return out;
}

J FixtureSource::regime_info(const cal::Date &) {
  J j;
  if(!read_json((fs::path(dir_) / "regime.json").string(), j)) return J();
  return j;
}

J FixtureSource::daily_info(const cal::Date &) {
  J j;
  if(!read_json((fs::path(dir_) / "daily.json").string(), j)) return J();
  return j;
}

std::vector<RecordedDecision> FixtureSource::decisions(const cal::Date &day) {
  std::vector<RecordedDecision> out;
  for(const J &j : read_jsonl((fs::path(dir_) / "decisions.jsonl").string())) {
    RecordedDecision d;
    if(!j.contains("time") || !cal::parse_time(j["time"].get<std::string>(), d.time)) continue;
    if(cal::to_et(d.time).date != day) continue;
    d.decision = j.value("decision", J::object());
    out.push_back(d);
  }
  std::stable_sort(out.begin(), out.end(), [](const RecordedDecision &a, const RecordedDecision &b) { return a.time < b.time; });
  return out;
}

std::vector<std::string> OsaFileSource::symbols(const cal::Date &day) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(fs::path(osa_) / "var/osa_sip/cache/bars1m" / cal::iso(day), ec))
    if(e.path().extension() == ".json") out.push_back(e.path().stem().string());
  std::sort(out.begin(), out.end());
  return out;
}

std::vector<Bar> OsaFileSource::bars(const std::string &symbol, const cal::Date &day) {
  J j;
  if(!read_json((fs::path(osa_) / "var/osa_sip/cache/bars1m" / cal::iso(day) / (symbol + ".json")).string(), j)) return {};
  return parse_bars(j);
}

std::vector<PlanRow> OsaFileSource::plan(const cal::Date &day) {
  std::string text;
  struct stat st {};
  if(!read_text(plan_csv_, text) || ::stat(plan_csv_.c_str(), &st) != 0) return {};
  std::vector<PlanRow> rows = parse_plan_csv(text, static_cast<Ts>(st.st_mtime)), out;
  for(const PlanRow &r : rows)
    if(cal::to_et(r.time).date == day) out.push_back(r);
  return out;
}

std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> rows(1);
  std::string cell;
  bool q = false;
  rows.back().reserve(64);
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"' && i + 1 < text.size() && text[i + 1] == '"') {
        cell += '"';
        i++;
      } else if(c == '"') q = false;
      else cell += c;
    } else if(c == '"') q = true;
    else if(c == ',') {
      rows.back().push_back(cell);
      cell.clear();
    } else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      rows.back().push_back(cell);
      cell.clear();
      rows.emplace_back();
    } else cell += c;
  }
  if(!cell.empty() || !rows.back().empty()) rows.back().push_back(cell);
  while(!rows.empty() && (rows.back().empty() || (rows.back().size() == 1 && rows.back()[0].empty()))) rows.pop_back();
  return rows;
}

static double csv_num(const std::string &s) {
  if(s.empty()) return NAN;
  char *e = nullptr;
  double d = std::strtod(s.c_str(), &e);
  return (e && *e == 0) ? d : NAN;
}

// the old OSA's short list: ST_Rank,Side,Session_Day,Session_Phase,Ticker,...,Short_Score,...,Short_Entry,Short_Add,
// Stop_Cover,...,Cover_Target_1..4,Reward_Risk,...,Change,RVOL,...,Direction,...
static std::vector<PlanRow> parse_short_rows(const std::vector<std::vector<std::string>> &rows,
                                             const std::map<std::string, size_t> &col, Ts stamp) {
  std::vector<PlanRow> out;
  auto get = [&](const std::vector<std::string> &r, const char *k) -> std::string {
    auto it = col.find(k);
    return it == col.end() || it->second >= r.size() ? "" : r[it->second];
  };
  auto price = [&](const std::string &s) -> Px {
    double d = csv_num(s);
    return std::isfinite(d) ? px(d) : 0;
  };
  for(size_t i = 1; i < rows.size(); i++) {
    const auto &r = rows[i];
    std::string side = get(r, "Side");
    if(!side.empty() && side != "short") continue;
    PlanRow p;
    p.time = stamp;
    p.side = Dir::Short;
    p.symbol = get(r, "Ticker");
    p.buy = price(get(r, "Short_Entry"));
    p.add = price(get(r, "Short_Add"));
    p.stop = price(get(r, "Stop_Cover"));
    p.t1 = price(get(r, "Cover_Target_1"));
    p.t2 = price(get(r, "Cover_Target_2"));
    p.reward_risk = csv_num(get(r, "Reward_Risk"));
    p.score = csv_num(get(r, "Short_Score"));
    p.direction = get(r, "Direction");
    p.session_day = get(r, "Session_Day");
    p.session_phase = get(r, "Session_Phase");
    p.change = csv_num(get(r, "Change"));
    p.rvol = csv_num(get(r, "RVOL"));
    if(!p.symbol.empty() && p.buy > 0 && p.stop > 0) out.push_back(p);
  }
  return out;
}

std::string plan_csv_path(const std::string &root, bool short_side, const std::string &phase) {
  fs::path reports = fs::path(root) / "screeners/sip/reports";
  if(!short_side) return (reports / "sip_daytrade_top10.csv").string();
  if(!phase.empty()) {
    std::error_code ec;
    fs::path own = reports / ("sip_daytrade_short_top10_" + phase + ".csv");
    if(fs::exists(own, ec)) return own.string();
  }
  return (reports / "sip_daytrade_short_top10.csv").string();
}

std::string long_plan_csv(const std::string &root, const std::string &phase, bool extended) {
  fs::path reports = fs::path(root) / "screeners/sip/reports";
  std::string blended = (reports / "sip_daytrade_top10.csv").string();
  if(!extended || !(phase == "pre" || phase == "regular" || phase == "post")) return blended;
  fs::path own = reports / ("sip_daytrade_top10_" + phase + ".csv");
  std::error_code ec;
  if(phase == "regular" && !fs::exists(own, ec)) return blended;
  return own.string();
}

std::string plan_twin_path(const std::string &csv) {
  fs::path p(csv);
  fs::path reports = p.parent_path();
  if(reports.filename() != "reports" || reports.parent_path().filename() != "sip" ||
     reports.parent_path().parent_path().filename() != "screeners")
    return "";
  fs::path root = reports.parent_path().parent_path().parent_path();
  return (root / "var/internal/screeners/sip/reports" / p.filename()).string();
}

void add_news_ratings(std::vector<PlanRow> &rows, const std::string &twin_text) {
  auto t = csv_rows(twin_text);
  if(t.size() < 2) return;
  size_t tk = SIZE_MAX, nr = SIZE_MAX, nt = SIZE_MAX;
  for(size_t i = 0; i < t[0].size(); i++) {
    if(t[0][i] == "Ticker") tk = i;
    if(t[0][i] == "News_Hot_Rating") nr = i;
    if(t[0][i] == "News_Hot_Time") nt = i;
  }
  if(tk == SIZE_MAX || nr == SIZE_MAX) return;
  std::map<std::string, std::pair<std::string, std::string>> by;
  for(size_t i = 1; i < t.size(); i++)
    if(tk < t[i].size() && nr < t[i].size() && !t[i][nr].empty())
      by.emplace(t[i][tk], std::make_pair(t[i][nr], nt < t[i].size() ? t[i][nt] : std::string()));
  for(PlanRow &r : rows) {
    if(!r.news_rating.empty()) continue;
    auto it = by.find(r.symbol);
    if(it == by.end()) continue;
    r.news_rating = it->second.first;
    r.news_time = it->second.second;
  }
}

std::vector<PlanRow> session_list_rows(const std::vector<PlanRow> &rows, const std::string &phase, const std::string &day) {
  std::vector<PlanRow> out;
  if(rows.empty()) return out;
  if((phase == "pre" || phase == "post") && rows[0].session_phase != phase) return out;   // another session's list
  for(const PlanRow &r : rows)
    if(r.session_day.empty() || r.session_day.substr(0, 10) == day) out.push_back(r);
  return out;
}

std::vector<PlanRow> parse_plan_csv(const std::string &text, Ts stamp) {
  std::vector<PlanRow> out;
  auto rows = csv_rows(text);
  if(rows.size() < 2) return out;
  std::map<std::string, size_t> col;
  for(size_t i = 0; i < rows[0].size(); i++) col[rows[0][i]] = i;
  if(col.count("Short_Entry")) return parse_short_rows(rows, col, stamp);
  auto get = [&](const std::vector<std::string> &r, const char *k) -> std::string {
    auto it = col.find(k);
    return it == col.end() || it->second >= r.size() ? "" : r[it->second];
  };
  auto num = [](const std::string &s) -> double {
    if(s.empty()) return NAN;
    char *e = nullptr;
    double d = std::strtod(s.c_str(), &e);
    return (e && *e == 0) ? d : NAN;
  };
  auto price = [&](const std::string &s) -> Px {
    double d = num(s);
    return std::isfinite(d) ? px(d) : 0;
  };
  for(size_t i = 1; i < rows.size(); i++) {
    const auto &r = rows[i];
    PlanRow p;
    p.time = stamp;
    p.symbol = get(r, "Ticker");
    p.buy = price(get(r, "Buy_Start"));
    p.add = price(get(r, "Add_Price"));
    p.stop = price(get(r, "Stop_Exit"));
    p.t1 = price(get(r, "Sell_Target_1"));
    p.t2 = price(get(r, "Sell_Target_2"));
    p.reward_risk = num(get(r, "Reward_Risk"));
    p.score = num(get(r, "Day_Trade_Score"));
    p.direction = get(r, "Direction");
    p.entry_style = get(r, "Entry_Style");
    p.entry_state = get(r, "Entry_State");
    p.session_day = get(r, "Session_Day");
    p.session_phase = get(r, "Session_Phase");
    p.change = num(get(r, "Change"));
    p.rvol = num(get(r, "RVOL"));
    p.catalyst = num(get(r, "DT_Catalyst"));
    p.reference_price = num(get(r, "Reference_Price"));
    if(!(std::isfinite(p.reference_price) && p.reference_price != 0)) p.reference_price = num(get(r, "Close"));
    p.atr_pct = num(get(r, "ATR_Pct"));
    p.atr14 = num(get(r, "ATR_14"));
    p.resistance = num(get(r, "Resistance"));
    p.session_high = num(get(r, "Session_High"));
    p.toxicity = num(get(r, "Toxicity"));
    p.toxicity_why = get(r, "Toxicity_Reasons");
    p.fund = is_fund_name(get(r, "Company"));
    if(!p.symbol.empty() && p.buy > 0 && p.stop > 0) out.push_back(p);
  }
  return out;
}

}  // namespace osa
