// SPDX-License-Identifier: GPL-3.0-or-later
// news_keys.h: the key store reader of every osa_prod data service (news, market data, lists): keys come from the
// encrypted secrets database the way the old OSA reads them (drsecrets / EPDB: `source drsecrets.sh <group>` exports a
// group's variables in a shell), never from a plain file.
//
// etc/key_map.json ($OSA_PROD_DATA/etc/key_map.json when it exists, else the repo's) maps each key record a request
// names (news/finviz, market/alpaca ...) and its fields to a drsecrets group and variable:
//   {"schema": "key_map/1", "drsecrets": "<path of drsecrets.sh, optional>",
//    "records": {"market/alpaca": {"group": "news", "fields": {"key_id": "<VARIABLE>", "secret_key": "<VARIABLE>"}}}}
// The file holds names only (a value that is not a variable name is refused). A field is read
//   1. from the process environment, when the job was started with the group already loaded (the old OSA's osa_keys.sh);
//   2. else by running drsecrets.sh once per group in a child shell (`. drsecrets.sh <group>`, its output and errors
//      to /dev/null) that writes the group's mapped variables to a pipe; 30 s at most.
// A record names the feeds it serves ("feeds": ["news/<provider>", "market/<provider>"], etc/feeds.json): a record whose
// every feed is disabled is not loaded (field() refuses it by name, and its variables are left out of the group
// read), so a disabled provider never has its key in the process (docs/data_providers.md "The feeds registry").
// Values stay in this process's memory: never written, logged or put in an error text (errors name the record, field
// and group only). The drsecrets script: the map's "drsecrets", else $OSA_DRSECRETS; with
// neither, no key is read.
#ifndef OSA_NEWS_KEYS_H
#define OSA_NEWS_KEYS_H

#include <functional>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "json_io.h"
#include "news_fetch_live.h"

namespace osa::news {

struct KeyMap {
  struct Rec {
    std::string group;
    std::map<std::string, std::string> fields;   // field -> variable
    std::vector<std::string> feeds;              // "<stack>/<provider>" it serves ([] = not a feed's key)
  };
  std::string drsecrets;
  std::map<std::string, Rec> records;
};
bool load_key_map(const J &j, KeyMap &out, std::vector<std::string> &errs);
// $OSA_PROD_DATA/etc/key_map.json, else <repo>/etc/key_map.json; false with errs when refused or missing
bool load_key_map_file(const std::string &prod_data, const std::string &repo_dir, KeyMap &out, std::vector<std::string> &errs);

class StoreKeys : public KeyReader {
public:
  explicit StoreKeys(KeyMap map) : map_(std::move(map)) {}
  bool field(const std::string &record, const std::string &field, std::string &out) override;
  // why the last field() failed (names only, never a value)
  const std::string &why() const { return why_; }
  // the feeds registry's answer for "<stack>/<provider>" (true = in use); unset = every feed in use
  using FeedOn = std::function<bool(const std::string &feed, std::string &why)>;
  void set_feed_on(FeedOn f) { feed_on_ = std::move(f); }
  // false when every feed of the record is disabled (why: which, and the reason)
  bool record_in_use(const std::string &record, std::string *why = nullptr) const;

private:
  bool load_group(const std::string &group);
  KeyMap map_;
  FeedOn feed_on_;
  std::map<std::string, std::map<std::string, std::string>> groups_;   // group -> variable -> value (memory only)
  std::map<std::string, std::string> failed_;                          // group -> why
  std::string why_;
};

// the key reader of a live run: the key map and drsecrets. When the map is missing or refused no key is sent (every
// field() fails); why() says so, by name only.
class LiveKeys : public KeyReader {
public:
  LiveKeys(const std::string &prod_data, const std::string &repo_dir);   // with the feeds registry of prod_data
  bool field(const std::string &record, const std::string &field, std::string &out) override;
  bool ready() const { return store_ != nullptr; }
  std::string why() const { return store_ ? store_->why() : why_; }

private:
  std::unique_ptr<StoreKeys> store_;
  std::string why_;
};

}  // namespace osa::news

#endif
