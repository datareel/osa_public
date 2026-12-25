// SPDX-License-Identifier: GPL-3.0-or-later
#include "api_model.h"

#include <ctime>

#include "ai_limits.h"
#include "calendar.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <thread>

namespace fs = std::filesystem;

namespace osa {

namespace {

std::string stamp_of(Ts now) {
  std::string s = cal::et_iso(now);
  for(char &c : s)
    if(c == ':' || c == '-' || c == 'T') c = '_';
  return s;
}

// a ``` fence (with or without a language word) taken off
std::string unfence(std::string t) {
  auto trim = [](std::string &x) {
    size_t a = x.find_first_not_of(" \t\r\n"), b = x.find_last_not_of(" \t\r\n");
    x = a == std::string::npos ? std::string() : x.substr(a, b - a + 1);
  };
  trim(t);
  if(t.rfind("```", 0) == 0) {
    size_t nl = t.find('\n');
    t = nl == std::string::npos ? std::string() : t.substr(nl + 1);
    size_t end = t.rfind("```");
    if(end != std::string::npos) t = t.substr(0, end);
    trim(t);
  }
  return t;
}

}  // namespace

ApiModel::ApiModel(const AiSettings &ai, bool enabled, ApiDeps deps)
    : model_(ai.model), timeout_(ai.timeout_sec), price_in_(ai.price_in_usd_per_mtok), price_out_(ai.price_out_usd_per_mtok),
      enabled_(enabled), d_(std::move(deps)) {}

std::string ApiModel::url(const std::string &) {
  return "";   // the vendor endpoint is not shipped: the transport you hand in (ApiDeps::post) owns it
}

std::string ApiModel::request_body(const std::string &model, const std::string &text) {
  J b{{"model", model}, {"input", text}, {"format", "json"}};
  return b.dump();
}

bool ApiModel::parse_reply(const std::string &body, double price_in, double price_out, std::string &text, double &cost,
                              std::string &why) {
  J reply;
  try {
    reply = J::parse(body);
  } catch(...) {
    why = "the reply is not JSON";
    return false;
  }
  if(!reply.is_object()) {
    why = "the reply is not a JSON object";
    return false;
  }
  cost = 0;
  if(reply.contains("usage") && reply["usage"].is_object()) {
    const J &u = reply["usage"];
    auto n = [&](const char *k) { return u.contains(k) && u[k].is_number() ? u[k].get<double>() : 0.0; };
    double tin = n("input_tokens"), tout = n("output_tokens");
    cost = std::round((tin * price_in + tout * price_out) / 1e6 * 1e6) / 1e6;
  }
  text.clear();
  if(reply.contains("output") && reply["output"].is_string()) text = reply["output"].get<std::string>();
  text = unfence(text);
  if(text.empty()) {
    why = "the reply has no answer text";
    return false;
  }
  return true;
}

bool ApiModel::call(const std::string &full_prompt, std::string &text, ModelReply &r) {
  // the gates: nothing below them (no key, no request) runs while one holds
  if(!enabled_) {
    r.error = "the core is disabled: no AI API call";
    return false;
  }
  if(d_.blocked) {
    std::string why = d_.blocked();
    if(!why.empty()) {
      r.error = why + ": no AI API call";
      return false;
    }
  }
  // the shared cooldown after a rate limit / overload answer (ai_limits.h, the owner 12/23: the rate limits)
  if(std::string lim = ai_limit_why("ai_api", static_cast<Ts>(std::time(nullptr))); !lim.empty()) {
    r.error = lim + ": no AI API call";
    r.limited = true;
    return false;
  }
  if(!d_.post || !d_.key) {
    r.error = "no AI API transport in this run (a replay, a test or this public build): no call";
    return false;
  }
  std::string key, why;
  if(!d_.key->get(key, why)) {
    r.error = "no AI API key: " + why;
    return false;
  }
  std::vector<std::string> headers{"Content-Type: application/json", "Authorization: Bearer " + key};
  std::fill(key.begin(), key.end(), '\0');
  std::string body = request_body(model_, full_prompt);
  auto t0 = std::chrono::steady_clock::now();
  auto left = [&]() {
    return timeout_ - static_cast<int>(std::chrono::duration_cast<std::chrono::seconds>(std::chrono::steady_clock::now() - t0).count());
  };
  AiPost::Reply got;
  bool answered = false;
  for(int wait : {0, 15, 45}) {   // busy (503) and rate (429) answers are usually brief
    if(wait) {
      if(left() - wait < 10) break;
      if(d_.sleep) d_.sleep(wait);
      else std::this_thread::sleep_for(std::chrono::seconds(wait));
    }
    calls_++;
    got = d_.post->post(url(model_), headers, body, std::max(10, left()));
    if(got.status == 200) {
      answered = true;
      break;
    }
    r.error = got.status ? "the AI API answered HTTP " + std::to_string(got.status) : "the AI API request failed: " + got.error;
    // a rate limit (429) is not tried again: the cooldown below holds every AI API call of the key instead
    if(got.status != 0 && got.status != 500 && got.status != 503 && !(got.status == 429 && !ai_limits_on())) break;
  }
  for(std::string &h : headers) std::fill(h.begin(), h.end(), '\0');
  if(!answered && (got.status == 429 || got.status == 503) && ai_limits_on()) {
    Ts until = ai_limit_hit("ai_api", static_cast<Ts>(std::time(nullptr)), 0, got.status == 429 ? "rate limited (HTTP 429)" : "overloaded (HTTP 503)");
    r.error += ", no AI API call until " + cal::et_iso(until) + " ET";
    r.limited = true;
  }
  if(answered) ai_limit_ok("ai_api");
  if(!answered) return false;
  std::string pwhy;
  double cost = 0;
  bool ok = parse_reply(got.body, price_in_, price_out_, text, cost, pwhy);
  r.cost_usd = cost;
  if(!ok) {
    r.error = pwhy;
    return false;
  }
  r.error.clear();
  return true;
}

ModelReply ApiModel::decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) {
  ModelReply r;
  std::string stamp = stamp_of(now);
  std::string full = prompt + "\n\nContext (JSON):\n" + context.dump(1) + "\n\nAnswer with the decision JSON only.";
  std::string text;
  if(!call(full, text, r)) return r;
  J d;
  try {
    d = J::parse(text);
  } catch(...) {
    r.error = "the reply is not JSON";
    return r;
  }
  // as the CLI backend: the context and the decision kept in the run's folder
  if(!folder.empty()) {
    atomic_write((fs::path(folder) / ("context_" + stamp + ".json")).string(), context.dump(1));
    atomic_write((fs::path(folder) / ("decision_" + stamp + ".json")).string(), d.dump(1));
  }
  r.ok = true;
  r.fresh = true;
  r.decision = d;
  return r;
}

ModelReply ApiModel::review(const std::string &prompt, const J &context, const std::string &staging, Ts) {
  ModelReply r;
  std::string full = prompt +
                     "\n\nYou cannot edit files here. Answer with one JSON object and nothing else: {\"notes\": \"<the whole "
                     "new notes.md>\", \"setups\": <the whole new setups.json value, or null to leave it as it is>}." +
                     "\n\nReview context (JSON):\n" + context.dump(1);
  std::string text;
  if(!call(full, text, r)) return r;
  J a;
  try {
    a = J::parse(text);
  } catch(...) {
    r.error = "the review reply is not JSON";
    return r;
  }
  if(!a.is_object() || !a.contains("notes") || !a["notes"].is_string()) {
    r.error = "the review reply has no notes text";
    return r;
  }
  if(!atomic_write((fs::path(staging) / "notes.md").string(), a["notes"].get<std::string>(), &r.error)) return r;
  if(a.contains("setups") && !a["setups"].is_null() &&
     !atomic_write((fs::path(staging) / "setups.json").string(), a["setups"].dump(1), &r.error))
    return r;
  r.ok = true;
  return r;
}

}  // namespace osa
