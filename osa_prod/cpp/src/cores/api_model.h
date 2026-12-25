// SPDX-License-Identifier: GPL-3.0-or-later
// api_model.h: the api backend of an ai_trader core (`"ai": {"backend": "api"}`; docs/ai_cores.md "The api backend"),
// the generic second AI backend (core ai_alt, shipped disabled). One request per decision with the prompt and the
// context as text, no tools and no file access; the reply's JSON (out of a ``` fence) is the decision. Its cost comes
// from the reply's token counts and the core's ai.price_in_usd_per_mtok / ai.price_out_usd_per_mtok, so the daily cost
// cap counts it as for ai_trader. Busy (503), rate (429) and server (500) answers are tried again after 15 and 45 s
// while the time limit allows.
//
// This public build ships the generic parts only: the gates, the key handling, the retries, the cost, the decision and
// review handling. The vendor call is a stub: no endpoint and no transport are shipped (live_api_deps hands none), so
// a core on this backend makes no call. To use a model service of your own, write an AiPost that speaks its API
// (request_body / parse_reply below are a neutral example format) and hand it in through ApiDeps.
//
// The seam: the model never opens a connection or a key store itself. It is handed
//   AiPost  the HTTPS POST (none shipped; tests: a stub that counts),
//   AiKey   the key (the live one: the key store through etc/key_map.json record ai/alt; names only in that file),
//   blocked the kill switch (the manager hands ai_halt_gate: $OSA_PROD_DATA/brokers/HALT).
// Before every call, in this order: a disabled core (enabled false when the model was made), the kill switch, then
// "no transport" (a replay, a test or this public build gets none) each end the call with an error and NO key read
// and NO request sent. The key is read only after those, once per call, and kept only for that call (never logged,
// never in an error).
#ifndef OSA_API_MODEL_H
#define OSA_API_MODEL_H

#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "models.h"

namespace osa {

// The key store record and field of the api backend's key (etc/key_map.json maps them to a key store group and variable)
inline constexpr const char *kApiKeyRecord = "ai/alt";
inline constexpr const char *kApiKeyField = "api_key";

class AiPost {
public:
  struct Reply {
    int status = 0;          // the HTTP status; 0: no answer (error says why)
    std::string body;
    std::string error;
  };
  virtual ~AiPost() = default;
  // POST `body` (JSON) to `url` with `headers` ("Name: value"), at most timeout_sec seconds
  virtual Reply post(const std::string &url, const std::vector<std::string> &headers, const std::string &body, int timeout_sec) = 0;
};

class AiKey {
public:
  virtual ~AiKey() = default;
  // The key into `out`; false with `why` (names only, never a value)
  virtual bool get(std::string &out, std::string &why) = 0;
};

struct ApiDeps {
  std::shared_ptr<AiPost> post;               // none: no call is made ("no transport")
  std::shared_ptr<AiKey> key;                 // none: no call is made
  std::function<std::string()> blocked;       // "" = may call; else why not (the kill switch)
  std::function<void(int)> sleep;             // the retry wait in seconds (none: std::this_thread::sleep_for)
};

class ApiModel : public AiModel {
public:
  ApiModel(const AiSettings &ai, bool enabled, ApiDeps deps);
  ModelReply decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) override;
  // The daily memory review: the model cannot edit files, so it answers {"notes": "<the whole notes.md>", "setups":
  // <the whole setups.json value or null>} and the model writes them to the staging folder (the code then checks
  // and saves them as for any AI core)
  ModelReply review(const std::string &prompt, const J &context, const std::string &staging, Ts now) override;
  bool can_review() const override { return true; }
  int calls() const { return calls_; }   // requests sent (tests)

  // The vendor endpoint of `model`: not shipped (""); the transport you hand in decides where a request goes
  static std::string url(const std::string &model);
  // The neutral example request: {"model": <model>, "input": <text>, "format": "json"}
  static std::string request_body(const std::string &model, const std::string &text);
  // The neutral example answer: {"output": "<text>", "usage": {"input_tokens": n, "output_tokens": n}}: the text (a
  // ``` fence taken off) and its cost from the token counts
  static bool parse_reply(const std::string &body, double price_in, double price_out, std::string &text, double &cost, std::string &why);

private:
  // the gates, the key, the request (with retries); `text` = the answer's text on true
  bool call(const std::string &full_prompt, std::string &text, ModelReply &r);
  std::string model_;
  int timeout_;
  double price_in_, price_out_;
  bool enabled_;
  ApiDeps d_;
  int calls_ = 0;
};

}  // namespace osa

#endif
