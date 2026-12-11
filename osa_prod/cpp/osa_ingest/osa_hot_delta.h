// osa_hot_delta.h: the hot list's changes-only records (KIND_HOT_DELTA, 12/09/2026)
//
// news/hot/hot_list.json is about 2.6 MB ({"updated": ..., "items": [~1,170 entries]}) and changes every few seconds,
// mostly a few entries' checks. A whole copy a minute made the day database grow ~160 MB an hour (27 GB on 12/08, the
// 18:39 freeze). osa_ingest now writes a whole copy (KIND_HOT_STATE) now and then and, between them, only what
// changed (KIND_HOT_DELTA):
//
//   {"top": {every field but items}, "upsert": [new or changed entries], "remove": ["key", ...],
//    "order": ["key", ...]}                 "order" only when the entries' order is not the one hot_apply makes
//
// Entries are matched by their "key". A reader keeps the last whole copy and applies the deltas after it in order;
// hot_apply(base, hot_delta(base, now)) == now exactly (the writer checks that before it writes a delta). A delta
// read without a whole copy before it is skipped (the next whole copy repairs the reader).
#ifndef OSA_HOT_DELTA_H
#define OSA_HOT_DELTA_H

#include <map>
#include <set>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osahot {

using json = nlohmann::json;

// the entries of a hot list document by key, in order; false when an entry has no string key or a key repeats
inline bool hot_index(const json &doc, std::vector<std::string> &order, std::map<std::string, const json *> &by_key) {
  order.clear(); by_key.clear();
  if(!doc.is_object()) return false;
  auto it = doc.find("items");
  if(it == doc.end()) return true;
  if(!it->is_array()) return false;
  for(const json &e : *it) {
    if(!e.is_object()) return false;
    auto k = e.find("key");
    if(k == e.end() || !k->is_string()) return false;
    std::string key = k->get<std::string>();
    if(by_key.count(key)) return false;
    by_key[key] = &e;
    order.push_back(key);
  }
  return true;
}

// apply a delta to a whole hot list document; false (doc unchanged) when the delta doesn't fit it
inline bool hot_apply(json &doc, const json &delta) {
  if(!delta.is_object()) return false;
  std::vector<std::string> order;
  std::map<std::string, const json *> by_key;
  if(!hot_index(doc, order, by_key)) return false;
  std::map<std::string, json> items;
  for(auto &kv : by_key) items[kv.first] = *kv.second;
  std::set<std::string> removed;
  if(delta.contains("remove")) {
    if(!delta["remove"].is_array()) return false;
    for(const json &k : delta["remove"]) {
      if(!k.is_string() || !items.count(k.get<std::string>())) return false;
      removed.insert(k.get<std::string>());
      items.erase(k.get<std::string>());
    }
  }
  std::vector<std::string> added;
  if(delta.contains("upsert")) {
    if(!delta["upsert"].is_array()) return false;
    for(const json &e : delta["upsert"]) {
      if(!e.is_object() || !e.contains("key") || !e["key"].is_string()) return false;
      std::string key = e["key"].get<std::string>();
      if(!items.count(key)) added.push_back(key);
      items[key] = e;
    }
  }
  std::vector<std::string> next;
  if(delta.contains("order")) {
    if(!delta["order"].is_array()) return false;
    for(const json &k : delta["order"]) {
      if(!k.is_string() || !items.count(k.get<std::string>())) return false;
      next.push_back(k.get<std::string>());
    }
    if(next.size() != items.size()) return false;
  } else {
    for(auto &k : order) if(!removed.count(k)) next.push_back(k);
    for(auto &k : added) next.push_back(k);
  }
  json out = delta.contains("top") && delta["top"].is_object() ? delta["top"] : json::object();
  if(out.contains("items")) return false;
  bool had_items = doc.contains("items");
  if(had_items || !next.empty()) {
    json arr = json::array();
    for(auto &k : next) arr.push_back(std::move(items[k]));
    out["items"] = std::move(arr);
  }
  doc = std::move(out);
  return true;
}

// the delta from base to now, or null when now can't be told as one (no keys, repeated keys, no items array)
inline json hot_delta(const json &base, const json &now) {
  std::vector<std::string> bo, no;
  std::map<std::string, const json *> bk, nk;
  if(!hot_index(base, bo, bk) || !hot_index(now, no, nk)) return json();
  if(base.contains("items") != now.contains("items")) return json();
  json d = json::object();
  json top = json::object();
  for(auto it = now.begin(); it != now.end(); ++it) if(it.key() != "items") top[it.key()] = it.value();
  d["top"] = std::move(top);
  json up = json::array(), rm = json::array();
  for(auto &k : bo) if(!nk.count(k)) rm.push_back(k);
  for(auto &k : no) {
    auto b = bk.find(k);
    if(b == bk.end() || *b->second != *nk[k]) up.push_back(*nk[k]);
  }
  d["upsert"] = std::move(up);
  d["remove"] = std::move(rm);
  json check = base;
  if(!hot_apply(check, d)) return json();
  if(check != now) {                          // the order moved: say it
    json ord = json::array();
    for(auto &k : no) ord.push_back(k);
    d["order"] = std::move(ord);
    check = base;
    if(!hot_apply(check, d) || check != now) return json();
  }
  return d;
}

}  // namespace osahot

#endif  // OSA_HOT_DELTA_H
