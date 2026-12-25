// SPDX-License-Identifier: GPL-3.0-or-later
#include "halts.h"

#include <cstdio>
#include <filesystem>
#include <fstream>

namespace fs = std::filesystem;

namespace osa {

namespace {

std::string text_at(const J &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

// "2026-12-23T14:30:37Z" -> UTC seconds (0: not a time)
Ts utc_of(const std::string &s) {
  int y = 0, mo = 0, d = 0, h = 0, mi = 0, se = 0;
  if(std::sscanf(s.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &y, &mo, &d, &h, &mi, &se) != 6) return 0;
  return static_cast<Ts>(cal::days_from_civil(cal::Date{y, mo, d})) * 86400 + h * 3600 + mi * 60 + se;
}

// "12/23/2026 09:40:37" (US Eastern) -> UTC seconds (0: no time of day: "12/23/2026", or empty)
Ts resume_of(const std::string &s) {
  int y = 0, mo = 0, d = 0, h = 0, mi = 0, se = 0;
  if(std::sscanf(s.c_str(), "%2d/%2d/%4d %2d:%2d:%2d", &mo, &d, &y, &h, &mi, &se) != 6) return 0;
  return cal::from_et(cal::Date{y, mo, d}, h * 60 + mi) + se;
}

std::string key_of(const std::string &symbol, const Halt &h) {
  return symbol + "|" + std::to_string(h.halted) + "|" + std::to_string(h.resumed);
}

}  // namespace

bool parse_halt_item(const J &item, std::string &symbol, Halt &h, Ts &fetched) {
  if(!item.is_object() || text_at(item, "kind") != "halt") return false;
  auto sy = item.find("symbols");
  if(sy == item.end() || !sy->is_array() || sy->empty() || !(*sy)[0].is_string()) return false;
  symbol = (*sy)[0].get<std::string>();
  h.halted = utc_of(text_at(item, "time"));
  fetched = utc_of(text_at(item, "fetched"));
  h.text = text_at(item, "title");
  auto ex = item.find("extra");
  h.resumed = ex != item.end() && ex->is_object() ? resume_of(text_at(*ex, "resumed")) : 0;
  return h.halted > 0 && fetched > 0;
}

FileHaltSource::FileHaltSource(std::string prod_data, cal::Date day, std::string record)
    : file_((fs::path(prod_data) / "news" / "items" / (cal::iso(day) + ".jsonl")).string()), record_(std::move(record)) {
  if(record_.empty()) return;
  for(const J &r : read_jsonl(record_))
    if(r.is_object() && text_at(r, "type") == "halt" && r.contains("t") && r["t"].is_number_integer()) given_[text_at(r, "key")] = r["t"].get<Ts>();
}

void FileHaltSource::refresh() {
  std::error_code ec;
  const auto size = static_cast<long long>(fs::file_size(file_, ec));
  if(ec || size == offset_) return;
  if(size < offset_) {   // written again
    offset_ = 0;
    items_.clear();
  }
  std::ifstream in(file_, std::ios::binary);
  if(!in) return;
  in.seekg(offset_);
  std::string text(static_cast<size_t>(size - offset_), '\0');
  in.read(text.data(), static_cast<std::streamsize>(text.size()));
  text.resize(static_cast<size_t>(in.gcount()));
  size_t a = 0;
  for(size_t b; (b = text.find('\n', a)) != std::string::npos; a = b + 1) {   // a line still being written waits
    if(text.compare(a, b - a, "") == 0 || text.find("\"halt\"", a) >= b) continue;
    std::string sym;
    Seen s;
    if(parse_halt_item(J::parse(text.begin() + static_cast<long>(a), text.begin() + static_cast<long>(b), nullptr, false), sym, s.h, s.from))
      items_[sym].push_back(s);
  }
  offset_ += static_cast<long long>(a);
}

Halt FileHaltSource::get(const std::string &symbol, Ts now) {
  refresh();
  Halt best;
  auto it = items_.find(symbol);
  if(it == items_.end()) return best;
  for(const Seen &s : it->second) {
    auto g = given_.find(key_of(symbol, s.h));
    if((g != given_.end() ? g->second : s.from) > now) continue;
    if(s.h.halted >= best.halted) best = s.h;   // the last line of a halt has its newest state
  }
  if(best.halted > 0 && !record_.empty() && given_.emplace(key_of(symbol, best), now).second)
    append_jsonl(record_, J{{"type", "halt"}, {"symbol", symbol}, {"key", key_of(symbol, best)}, {"t", now}, {"text", best.text}});
  return best;
}

}  // namespace osa
