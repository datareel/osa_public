// SPDX-License-Identifier: GPL-3.0-or-later
#include "api_live.h"

#include <memory>

#include "broker_switches.h"
#include "news_keys.h"

namespace osa {

namespace {

class StoreAiKey : public AiKey {
public:
  StoreAiKey(std::string prod_data, std::string repo) : prod_data_(std::move(prod_data)), repo_(std::move(repo)) {}
  bool get(std::string &out, std::string &why) override {
    if(!keys_) keys_ = std::make_unique<news::LiveKeys>(prod_data_, repo_);   // the key map (names) read on the first call only
    if(keys_->field(kApiKeyRecord, kApiKeyField, out)) return true;
    why = keys_->why();
    return false;
  }

private:
  std::string prod_data_, repo_;
  std::unique_ptr<news::LiveKeys> keys_;
};

}  // namespace

std::function<std::string()> ai_halt_gate(const std::string &prod_data) {
  return [prod_data]() {
    std::string why;
    return halt_on(prod_data, &why) ? "kill switch on (" + (why.empty() ? std::string("HALT") : why) + ")" : std::string();
  };
}

ApiDeps live_api_deps(const std::string &prod_data, const std::string &repo) {
  ApiDeps d;
  // d.post: the vendor transport is not shipped in this public build (api_model.h); none = no call is made
  d.key = std::make_shared<StoreAiKey>(prod_data, repo);
  d.blocked = ai_halt_gate(prod_data);
  return d;
}

}  // namespace osa
