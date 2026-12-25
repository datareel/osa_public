// SPDX-License-Identifier: GPL-3.0-or-later
// ai_limits.cpp - the shared AI cooldown (see ai_limits.h)
#include "ai_limits.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <mutex>

#include "calendar.h"

namespace osa {

namespace fs = std::filesystem;

namespace {
std::mutex dir_mu;
bool dir_set = false;
std::string dir_value;

std::string lower(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

bool agent_ok(const std::string &a) {
  if(a.empty() || a.size() > 40) return false;
  for(char c : a)
    if(!(std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-')) return false;
  return true;
}

std::string file_of(const std::string &agent) {
  std::string d = ai_limits_dir();
  if(d.empty() || !agent_ok(agent)) return "";
  return (fs::path(d) / (agent + ".json")).string();
}

// "usage limit reached|1798050000" (the CLI's own form) or "resets at <epoch>": the first 10-digit number after the
// marker, when it is a plausible time
Ts reset_in(const std::string &text) {
  for(const char *mark : {"|", "reset"}) {
    size_t at = text.find(mark);
    while(at != std::string::npos) {
      size_t i = at, n = 0;
      while(i < text.size() && n < 40 && !std::isdigit(static_cast<unsigned char>(text[i]))) i++, n++;
      size_t j = i;
      while(j < text.size() && std::isdigit(static_cast<unsigned char>(text[j]))) j++;
      if(j - i == 10) {
        Ts t = static_cast<Ts>(std::stoll(text.substr(i, j - i)));
        if(t > 1500000000 && t < 4000000000) return t;
      }
      at = text.find(mark, at + 1);
    }
  }
  return 0;
}
}  // namespace

std::string ai_limits_dir() {
  std::lock_guard<std::mutex> g(dir_mu);
  if(dir_set) return dir_value;
  std::string root = data_root();
  if(root.empty()) return std::string();
  // shipped off (the owner's rule of 12/24: what a replay cannot prove goes in off until a live session):
  // $OSA_PROD_DATA/etc/ai_limits.json {"enabled": true} turns the cooldown on; no file, or anything else: off
  J on;
  if(!read_json((fs::path(root) / "etc" / "ai_limits.json").string(), on) || !on.is_object() || !on.value("enabled", false))
    return std::string();
  return (fs::path(root) / "var" / "ai_limits").string();
}

void reset_ai_limits_dir() {
  std::lock_guard<std::mutex> g(dir_mu);
  dir_set = false;
  dir_value.clear();
}

void set_ai_limits_dir(const std::string &dir) {
  std::lock_guard<std::mutex> g(dir_mu);
  dir_set = true;
  dir_value = dir;
}

std::string ai_limit_why(const std::string &agent, Ts now) {
  std::string f = file_of(agent);
  if(f.empty()) return "";
  J s;
  if(!read_json(f, s) || !s.is_object()) return "";
  Ts until = s.contains("blocked_until") && s["blocked_until"].is_number() ? s["blocked_until"].get<Ts>() : 0;
  if(until <= now) return "";
  std::string et = cal::et_iso(until);
  std::string hhmm = et.size() >= 16 ? et.substr(11, 5) : et;
  std::string why = s.contains("reason") && s["reason"].is_string() ? s["reason"].get<std::string>() : "";
  return agent + " rate limited until " + hhmm + " ET" + (why.empty() ? "" : " (" + why + ")");
}

bool cli_reply_limited(const std::string &reply_text, Ts &reset_at, std::string &what) {
  reset_at = 0;
  what.clear();
  std::string text = reply_text;
  int status = 0;
  J j = J::parse(reply_text, nullptr, false);
  if(j.is_object()) {
    // a normal answer is never a limit, whatever its text says (the AI may write about rate limits)
    bool is_error = j.contains("is_error") && j["is_error"].is_boolean() && j["is_error"].get<bool>();
    if(!is_error) return false;
    if(j.contains("api_error_status") && j["api_error_status"].is_number_integer()) status = j["api_error_status"].get<int>();
    text = j.contains("result") && j["result"].is_string() ? j["result"].get<std::string>() : std::string();
  }
  std::string t = lower(text);
  if(status == 429 || t.find("rate limit") != std::string::npos || t.find("rate_limit") != std::string::npos ||
     t.find("error: 429") != std::string::npos || t.find("429 ") != std::string::npos)
    what = "rate limited";
  else if(t.find("usage limit") != std::string::npos || t.find("limit reached") != std::string::npos)
    what = "usage limit reached";
  else if(status == 529 || status == 503 || t.find("overloaded") != std::string::npos || t.find("error: 529") != std::string::npos)
    what = "overloaded";
  if(what.empty()) return false;
  reset_at = reset_in(text);
  return true;
}

Ts ai_limit_hit(const std::string &agent, Ts now, Ts reset_at, const std::string &what, const AiLimitSettings &st) {
  std::string f = file_of(agent);
  Ts until = now + st.base_sec;
  if(f.empty()) return until;
  with_lock(f, [&]() {
    J s;
    if(!read_json(f, s) || !s.is_object()) s = J::object();
    int strikes = s.contains("strikes") && s["strikes"].is_number_integer() ? s["strikes"].get<int>() : 0;
    strikes = std::min(strikes + 1, 30);
    long long back = st.base_sec;
    for(int i = 1; i < strikes && back < st.cap_sec; i++) back *= 2;
    back = std::min<long long>(back, st.cap_sec);
    until = reset_at > now ? reset_at : now + back;
    J out{{"schema", "ai_limit/1"},
          {"agent", agent},
          {"blocked_until", until},
          {"blocked_until_et", cal::et_iso(until) + " ET"},
          {"strikes", strikes},
          {"last", now},
          {"reason", what + (reset_at > now ? ", reset time from the answer" : ", backoff " + std::to_string(back) + " s (" +
                                                                               std::to_string(strikes) + " in a row)")}};
    atomic_write(f, out.dump(1));
  });
  return until;
}

void ai_limit_ok(const std::string &agent) {
  std::string f = file_of(agent);
  if(f.empty()) return;
  J s;
  if(!read_json(f, s) || !s.is_object()) return;   // nothing to clear
  if(!(s.contains("strikes") && s["strikes"].is_number_integer() && s["strikes"].get<int>() > 0)) return;
  with_lock(f, [&]() {
    J cur;
    if(!read_json(f, cur) || !cur.is_object()) return;
    cur["strikes"] = 0;
    cur["blocked_until"] = 0;
    cur["reason"] = "";
    atomic_write(f, cur.dump(1));
  });
}

}  // namespace osa
