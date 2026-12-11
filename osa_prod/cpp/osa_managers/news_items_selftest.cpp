/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// news_items_selftest.cpp - the items layer driven by the Python parity tests
// (python/osa_news/tests/test_manager_cpp_items.py): one JSON request a line on stdin, one JSON answer a line on
// stdout (written with dumps_item, so an item answer is the store line itself).
//
//   {"op":"make_item","api","title","when":<text|number|null|{"ts":unix}>,"symbols","url","summary","publisher",
//    "kind","tags":<list|null>,"fetched":unix,"extra":{...}}          -> the item, or null
//   {"op":"merge","old","new"}                                       -> {"item","changed"}
//   {"op":"store_add","news_root","keep_days","max_per_symbol","items"} -> {"new","merged","too_old","symbols","items"}
//   {"op":"stats","news_root"}                                       -> Store.stats()
//   store_add takes "merge_batch_sec" too (11/23/2026); {"op":"store_flush","news_root","force"} -> {"written","held"};
//   {"op":"append_line","path","line"} another writer's line appended as it is
//   {"op":"store_add_beats","news_root","items"}  a fresh Store's add (a restarted manager's), its progress calls
//                                                 counted -> {"new","merged","beats"} (11/23/2026, the hang)
//   {"op":"pipe_write_beats","bytes","timeout"}   write_all_beating to a pipe nobody reads -> {"ok","beats",
//                                                 "error","seconds"}
//   {"op":"set_now","now":unix}                                      -> the fake clock (0 = real)
//   unescape / clean_text {"s","limit"} / normalize_title {"s"} / item_id {"title","ts"} / tag {"s"} /
//   clean_symbols {"symbols"} / parse_time {"when","eastern"} / parse_iso {"s"} / rate {"item"} /
//   subjects {"item","data"} / symbol_ratings {"item","data"} / title / islower / lower / upper / strip {"s"} / et_day {"ts"}
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <iostream>
#include <map>
#include <memory>
#include <string>

#include "news_items.h"
#include "news_store.h"

using namespace osan;

static When when_of(const ojson &w) {
  if (w.is_object() && w.contains("ts")) return When::at(w["ts"].get<double>());
  return When::from_json(w);
}

static std::vector<std::string> strings(const ojson &a) {
  std::vector<std::string> out;
  if (a.is_array())
    for (auto &v : a) {
      if (v.is_string()) out.push_back(v.get<std::string>());
      else if (v.is_null()) out.push_back("");
      else out.push_back(v.dump());
    }
  return out;
}

static std::string s_of(const ojson &r, const char *k) {
  return r.contains(k) && r[k].is_string() ? r[k].get<std::string>() : std::string();
}

int main() {
  std::map<std::string, std::unique_ptr<Store>> stores;
  std::map<std::string, std::unique_ptr<Companies>> companies;
  std::string line;
  while (std::getline(std::cin, line)) {
    if (line.empty()) continue;
    ojson out;
    try {
      ojson r = ojson::parse(line);
      std::string op = s_of(r, "op");
      if (op == "make_item") {
        std::vector<std::string> tags;
        bool have_tags = r.contains("tags") && r["tags"].is_array();
        if (have_tags) tags = strings(r["tags"]);
        ojson extra = r.contains("extra") ? r["extra"] : ojson();
        auto item = make_item(s_of(r, "api"), s_of(r, "title"), when_of(r.value("when", ojson())), strings(r.value("symbols", ojson::array())),
                              s_of(r, "url"), s_of(r, "summary"), s_of(r, "publisher"),
                              r.contains("kind") ? s_of(r, "kind") : std::string("news"), have_tags ? &tags : nullptr,
                              r.value("fetched", 0.0), extra.is_null() ? nullptr : &extra);
        out = item ? *item : ojson();
      } else if (op == "merge") {
        auto m = merge(r["old"], r["new"]);
        out = ojson::object();
        out["item"] = m.first;
        out["changed"] = m.second;
      } else if (op == "store_add" || op == "stats") {
        std::string root = s_of(r, "news_root");
        auto &st = stores[root];
        if (!st) st = std::make_unique<Store>(root, r.value("keep_days", 90), r.value("max_per_symbol", 400));
        if (r.contains("keep_days")) st->keep_days = r["keep_days"].get<int>();
        if (r.contains("max_per_symbol")) st->max_per_symbol = r["max_per_symbol"].get<int>();
        if (r.contains("merge_batch_sec")) st->merge_batch_sec = r["merge_batch_sec"].get<double>();
        if (r.contains("index_max_symbols")) st->index_max_symbols = r["index_max_symbols"].get<int>();
        if (op == "stats") {
          out = st->stats();   // as Store.stats() (the Python parity compares it whole: no extra fields)
        } else {
          std::vector<ojson> items;
          for (auto &i : r["items"]) items.push_back(i);
          AddStats s = st->add(items);
          out = ojson::object();
          out["new"] = s.new_items;
          out["merged"] = s.merged;
          out["too_old"] = s.too_old;
          out["symbols"] = ojson::array();
          for (auto &x : s.symbols) out["symbols"].push_back(x);
          out["items"] = s.items;
        }
      } else if (op == "append_line") {         // another writer's line, as it would append it (the tests)
        std::string path = s_of(r, "path");
        FILE *f = std::fopen(path.c_str(), "ab");
        if (!f) throw std::runtime_error("cannot append to " + path);
        std::string line = s_of(r, "line") + "\n";
        std::fwrite(line.data(), 1, line.size(), f);
        std::fclose(f);
        out = true;
      } else if (op == "store_flush") {
        auto &st = stores[s_of(r, "news_root")];
        if (!st) st = std::make_unique<Store>(s_of(r, "news_root"));
        out = ojson::object();
        out["written"] = st->flush(r.value("force", false));
        out["held"] = static_cast<long>(st->held_count());
      } else if (op == "store_add_beats") {
        Store st(s_of(r, "news_root"), r.value("keep_days", 90), r.value("max_per_symbol", 400));
        long beats = 0;
        st.progress = [&beats] { ++beats; };
        std::vector<ojson> items;
        for (auto &i : r["items"]) items.push_back(i);
        AddStats a = st.add(items);
        out = ojson::object();
        out["new"] = a.new_items;
        out["merged"] = a.merged;
        out["beats"] = beats;
      } else if (op == "pipe_write_beats") {
        int p[2];
        if (pipe(p) != 0) throw std::runtime_error("pipe failed");
        long beats = 0;
        std::string err;
        auto t0 = std::chrono::steady_clock::now();
        bool ok = write_all_beating(p[1], std::string(r.value("bytes", 1 << 20), 'x'), r.value("timeout", 3.0),
                                    [&beats] { ++beats; }, err);
        double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        close(p[0]);
        close(p[1]);
        out = ojson::object();
        out["ok"] = ok;
        out["beats"] = beats;
        out["error"] = err;
        out["seconds"] = static_cast<long>(sec + 0.5);
      } else if (op == "set_now") {
        set_fake_now(r.value("now", 0.0));
        out = true;
      } else if (op == "unescape") {
        out = html_unescape(s_of(r, "s"));
      } else if (op == "clean_text") {
        out = clean_text(s_of(r, "s"), r.value("limit", 0));
      } else if (op == "normalize_title") {
        out = normalize_title(s_of(r, "s"));
      } else if (op == "item_id") {
        out = item_id(s_of(r, "title"), r["ts"].get<double>());
      } else if (op == "tag") {
        out = tag(s_of(r, "s"));
      } else if (op == "clean_symbols") {
        out = clean_symbols(strings(r["symbols"]));
      } else if (op == "parse_time") {
        auto t = parse_time(when_of(r.value("when", ojson())), r.value("eastern", true));
        out = t ? ojson(*t) : ojson();
      } else if (op == "parse_iso") {
        auto t = parse_iso(s_of(r, "s"));
        out = t ? ojson(*t) : ojson();
      } else if (op == "et_day") {
        out = et_day(r["ts"].get<double>());
      } else if (op == "rate") {
        ojson item = r["item"];
        rate_apply(item);
        out = item;
      } else if (op == "subjects") {
        std::string data = s_of(r, "data");
        auto &c = companies[data];
        if (!c) c = std::make_unique<Companies>(data);
        out = subjects(r["item"], *c);
      } else if (op == "symbol_ratings") {
        std::string data = s_of(r, "data");
        auto &c = companies[data];
        if (!c) c = std::make_unique<Companies>(data);
        ojson item = r["item"];
        set_symbol_ratings(item, *c);
        out = item.contains("symbol_ratings") ? item["symbol_ratings"] : ojson::object();
      } else if (op == "title") {
        out = py_title(s_of(r, "s"));
      } else if (op == "islower") {
        out = py_islower(s_of(r, "s"));
      } else if (op == "lower") {
        out = py_lower(s_of(r, "s"));
      } else if (op == "upper") {
        out = py_upper(s_of(r, "s"));
      } else if (op == "strip") {
        out = py_strip(s_of(r, "s"));
      } else {
        out = ojson{{"error", "unknown op " + op}};
      }
    } catch (const std::exception &e) {
      out = ojson{{"error", e.what()}};
    }
    std::string text = dumps_item(out);
    std::fwrite(text.data(), 1, text.size(), stdout);
    std::fputc('\n', stdout);
    std::fflush(stdout);
  }
  return 0;
}
