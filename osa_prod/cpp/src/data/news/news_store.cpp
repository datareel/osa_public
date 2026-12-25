// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_store.h"

#include <algorithm>
#include <filesystem>
#include <set>

#include "news_rating.h"

namespace osa::news {

Store::Store(const std::string &prod_data, int keep_days) : dir_(prod_data + "/news/items"), keep_days_(keep_days) {}

std::string Store::day_path(const std::string &day) const { return dir_ + "/" + day + ".jsonl"; }

void Store::index_sids(DayIndex &d, const std::string &text, bool reset) {
  if(reset) d.by_sid.clear();
  size_t pos = 0;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    if(nl == std::string::npos) break;
    std::string l = text.substr(pos, nl - pos);
    size_t t2 = l.rfind('\t');
    if(t2 != std::string::npos && l.find('\t') < t2) d.by_sid[l.substr(0, t2)] = l.substr(t2 + 1);
    pos = nl + 1;
  }
}

void Store::index_lines(DayIndex &d, const std::string &text, bool reset) {
  if(reset) d.by_id.clear();
  size_t pos = 0;
  while(pos < text.size()) {
    size_t nl = text.find('\n', pos);
    if(nl == std::string::npos) break;   // a torn last line: not an item
    Item it;
    if(nl > pos && from_line(text.substr(pos, nl - pos), it)) {
      d.by_id[it.id] = std::move(it);
    }
    pos = nl + 1;
  }
}

int Store::prune(const std::string &prod_data, Ts now, int retain_days) {
  namespace fs = std::filesystem;
  std::string oldest = et_day(now - static_cast<Ts>(retain_days) * 86400);
  std::set<std::string> days;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(prod_data + "/news/items", ec)) {
    std::string n = e.path().filename().string();
    // YYYY-MM-DD then .jsonl / .sid / anything the store keeps beside a day
    if(n.size() < 11 || n[4] != '-' || n[7] != '-' || n[10] != '.') continue;
    std::string day = n.substr(0, 10);
    if(day >= oldest) continue;
    if(fs::remove(e.path(), ec)) days.insert(day);
  }
  return static_cast<int>(days.size());
}

AddStats Store::add(const std::vector<Item> &items, Ts now) {
  AddStats st;
  std::string oldest = et_day(now - static_cast<Ts>(keep_days_) * 86400);
  std::map<std::string, std::vector<const Item *>> by_day;
  for(const auto &i : items) {
    std::string d = et_day(i.time);
    if(d < oldest) {
      st.too_old++;
      continue;
    }
    by_day[d].push_back(&i);
  }
  for(auto &kv : by_day) {
    DayIndex &d = days_[kv.first];
    AddStats before = st;
    std::string why, sids, sid_path = dir_ + "/" + kv.first + ".sid";
    // the source ids other writers added since the last look (nothing written here)
    locked_read_append(sid_path, d.sid_mark, [&](const std::string &tail, bool reset) {
      index_sids(d, tail, reset);
      return std::string();
    });
    bool ok = locked_read_append(day_path(kv.first), d.mark, [&](const std::string &tail, bool reset) {
      index_lines(d, tail, reset);
      std::string out;
      for(const Item *ip : kv.second) {
        const Item &nw = *ip;
        std::string sid = nw.source_id.empty() ? "" : nw.api + "\t" + nw.source_id;
        auto found = d.by_id.find(nw.id);
        bool by_sid = false;
        if(found == d.by_id.end() && !sid.empty()) {
          auto u = d.by_sid.find(sid);
          if(u != d.by_sid.end()) {
            found = d.by_id.find(u->second);
            by_sid = found != d.by_id.end();
          }
        }
        if(!sid.empty() && !d.by_sid.count(sid)) {
          d.by_sid[sid] = found == d.by_id.end() ? nw.id : found->first;
          sids += sid + "\t" + d.by_sid[sid] + "\n";
        }
        if(found == d.by_id.end()) {
          d.by_id[nw.id] = nw;
          out += to_line(nw) + "\n";
          st.new_items++;
          st.written.push_back(nw);
          continue;
        }
        Item merged = found->second;
        if(merge(merged, nw)) {
          rate(merged);   // as the old OSA's store: a merge (a summary filled in) is rated again
          found->second = merged;
          out += to_line(merged) + "\n";
          st.merged++;
          st.written.push_back(merged);
        } else if(by_sid) st.sid_duplicates++;
        else st.duplicates++;
      }
      return out;
    }, &why);
    if(!ok) {   // nothing of this day was written: forget the index (read again next time) and say so
      days_.erase(kv.first);
      before.ok = false;
      before.error = why;
      st = before;
      continue;
    }
    if(!sids.empty()) locked_read_append(sid_path, d.sid_mark, [&](const std::string &tail, bool reset) {
      index_sids(d, tail, reset);
      return sids;
    });
  }
  return st;
}

std::vector<Item> Store::day_items(const std::string &day, int *bad) const {
  std::string text;
  std::vector<Item> out;
  int nbad = 0;
  if(read_text(day_path(day), text)) {
    std::map<std::string, size_t> at;
    size_t pos = 0;
    while(pos < text.size()) {
      size_t nl = text.find('\n', pos);
      if(nl == std::string::npos) break;
      Item it;
      if(nl > pos) {
        if(from_line(text.substr(pos, nl - pos), it)) {
          auto f = at.find(it.id);
          if(f == at.end()) {
            at[it.id] = out.size();
            out.push_back(std::move(it));
          } else out[f->second] = std::move(it);
        } else nbad++;
      }
      pos = nl + 1;
    }
  }
  if(bad) *bad = nbad;
  return out;
}

}  // namespace osa::news
