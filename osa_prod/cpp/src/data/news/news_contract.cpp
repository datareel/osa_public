// SPDX-License-Identifier: GPL-3.0-or-later
#include "output_root.h"
#include "news_contract.h"

#include <unistd.h>

#include <algorithm>
#include <filesystem>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "news_source.h"

namespace fs = std::filesystem;

namespace osa::news {

std::string staging_root(const std::string &prod_data) { return read_output_root(prod_data).root; }   // staging until the takeover hands the root over

std::string bus_line(const std::string &id, const std::string &time_text, double ts, const std::string &kind,
                     const std::vector<std::string> &symbols, const std::string &rating, const std::string &title,
                     const std::string &source, const std::string &by) {
  OJ e = OJ::object();
  e["id"] = id;
  e["time"] = time_text;
  e["ts"] = ts;
  e["kind"] = kind;
  e["symbols"] = symbols;
  e["rating"] = rating;
  e["title"] = title;
  e["source"] = source;
  e["by"] = by;
  return py_dumps(e);
}

std::string wake_text(double ts, const std::string &id, const std::string &kind, const std::vector<std::string> &symbols) {
  OJ w = OJ::object();
  w["time"] = ts;
  w["id"] = id;
  w["kind"] = kind;
  w["symbols"] = symbols;
  return py_dumps(w);
}

std::string halts_alert_text(double at, const std::string &local, const std::string &reason) {
  auto s = [](const std::string &v) { return OJ(v).dump(-1, ' ', true, OJ::error_handler_t::replace); };
  return "{\n \"at\": " + py_float(at) + ",\n \"local\": " + s(local) + ",\n \"reason\": " + s(reason) + "\n}";
}

static std::string title_head(const std::string &t, size_t n) {   // the first n characters (code points)
  size_t i = 0, count = 0;
  while(i < t.size() && count < n) {
    unsigned char c = static_cast<unsigned char>(t[i]);
    i += c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : 4;
    count++;
  }
  return t.substr(0, std::min(i, t.size()));
}

bool strong_rating(const std::string &r) { return r == "explode" || r == "up_lot" || r == "down_lot" || r == "dumped"; }

static ExportReport export_locked(const std::string &prod_data, const std::string &staging, const std::string &watch_file, Ts now,
                                  const std::string &host_in) {
  ExportReport rep;
  std::string state_dir = staging + "/.osa_export";
  J cursor;
  if(!read_json(state_dir + "/cursor.json", cursor) || !cursor.is_object()) cursor = J::object();
  J sent;
  std::string today = et_day(now);
  if(!read_json(state_dir + "/bus_sent.json", sent) || !sent.is_object() || sent.value("day", "") != today)
    sent = J{{"day", today}, {"keys", J::array()}};
  std::set<std::string> sent_keys;
  for(const auto &k : sent["keys"])
    if(k.is_string()) sent_keys.insert(k.get<std::string>());

  // 1. the day files: the complete lines appended since the last export, byte for byte
  std::vector<std::string> days;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(prod_data + "/news/items", ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == 16 && n.compare(10, 6, ".jsonl") == 0) days.push_back(n.substr(0, 10));
  }
  std::sort(days.begin(), days.end());
  std::vector<Item> fresh;
  for(const auto &day : days) {
    std::string text;
    long long off = cursor.contains(day) ? cursor[day].get<long long>() : 0;
    std::error_code size_ec;
    auto size = fs::file_size(prod_data + "/news/items/" + day + ".jsonl", size_ec);
    if(!size_ec && off > 0 && static_cast<long long>(size) == off) continue;   // nothing new in this day
    if(!read_text(prod_data + "/news/items/" + day + ".jsonl", text)) continue;
    if(off > static_cast<long long>(text.size())) off = 0;   // the osa_prod file was replaced: copy it again from its start
    size_t end = text.rfind('\n');
    if(end == std::string::npos || static_cast<long long>(end + 1) <= off) continue;
    std::string chunk = text.substr(static_cast<size_t>(off), end + 1 - static_cast<size_t>(off));
    FileMark m;
    std::string why;
    if(!locked_read_append(staging + "/db/news/store/" + day + "/news.jsonl", m, [&](const std::string &, bool) { return chunk; }, &why)) {
      rep.error = why;
      continue;
    }
    cursor[day] = static_cast<long long>(end + 1);
    rep.days++;
    size_t pos = 0;
    while(pos < chunk.size()) {
      size_t nl = chunk.find('\n', pos);
      Item it;
      if(from_line(chunk.substr(pos, nl - pos), it)) {
        rep.lines++;
        fresh.push_back(std::move(it));
      }
      pos = nl + 1;
    }
  }

  // 2. the bus: strong new items, once per symbol, rule and rating a day
  static unsigned seq = 0;
  std::string last_id, last_kind;
  std::vector<std::string> last_syms;
  std::string bus = staging + "/news/bus/events.jsonl", lines;
  for(const auto &it : fresh) {
    if(!strong_rating(it.rating) || it.symbols.size() > 3 || now - it.time > 6 * 3600) continue;
    for(const auto &sym : it.symbols) {
      std::string key = sym + "|" + it.rating_rule + "|" + it.rating;
      if(!sent_keys.insert(key).second) continue;
      sent["keys"].push_back(key);
      std::string id = std::to_string(static_cast<long long>(now) * 1000) + "-" + std::to_string(::getpid()) + "-" + std::to_string(seq++);
      std::string kind = it.kind == "halt" ? "halt" : "news";
      lines += bus_line(id, iso_utc(now), static_cast<double>(now), kind, {sym}, it.rating, title_head(it.title, 300), py_dumps(OJ(it.apis)),
                        "osa_news") + "\n";
      rep.bus_events++;
      last_id = id;
      last_kind = kind;
      last_syms = {sym};
    }
  }
  if(!lines.empty()) {
    FileMark m;
    locked_read_append(bus, m, [&](const std::string &, bool) { return lines; });
    atomic_write(staging + "/news/bus/wake", wake_text(static_cast<double>(now), last_id, last_kind, last_syms));
  }

  // 3. watch.json: the symbols the per-symbol and batch sources ask about, and when they last asked
  J w;
  if(!watch_file.empty() && read_json(watch_file, w) && w.is_object() && w.contains("symbols") && w["symbols"].is_object()) {
    Ts polled = 0;
    for(const auto &name : source_names()) {
      auto src = make_source(name);
      if(src && src->kind() != SourceKind::MarketWide) polled = std::max(polled, load_status(prod_data, name).last_try);
    }
    char hb[256] = {0};
    std::string host = host_in;
    if(host.empty() && ::gethostname(hb, sizeof hb - 1) == 0) host = hb;
    OJ out = OJ::object();
    out["updated"] = static_cast<double>(now);
    out["host"] = host;
    OJ syms = OJ::object();
    for(auto it = w["symbols"].begin(); it != w["symbols"].end(); ++it) {
      OJ s = OJ::object();
      s["tier"] = it.value().value("tier", 9);
      s["sources"] = it.value().contains("sources") ? OJ::parse(it.value()["sources"].dump()) : OJ::array();
      s["polled"] = static_cast<double>(polled);
      syms[it.key()] = s;
    }
    out["symbols"] = syms;
    rep.watch = atomic_write(staging + "/news/watch.json", out.dump(-1, ' ', true, OJ::error_handler_t::replace));
  }

  // 4. the halts alert: the halts source failed its polls in a row in a market session
  SourceStatus hs = load_status(prod_data, "nasdaq_halts");
  auto halts = make_source("nasdaq_halts");
  if(halts && hs.failures_in_row >= halts->settings.alert_after_failures && cal::session_at(now) != cal::Session::Closed &&
     hs.last_error_at >= now - 600) {
    std::string reason = "the news feed nasdaq_halts failed " + std::to_string(hs.failures_in_row) + " polls in a row in market hours: " +
                         hs.last_error;
    rep.halts_alert = atomic_write(staging + "/var/osa_news_manager/cpp_alert_feed_nasdaq_halts.json",
                                   halts_alert_text(static_cast<double>(now), cal::et_iso(now), reason));
  }

  atomic_write(state_dir + "/cursor.json", cursor.dump(1) + "\n");
  atomic_write(state_dir + "/bus_sent.json", sent.dump(1) + "\n");
  return rep;
}

// one export at a time: the minute's check and the live stream both export (A484), and each reads and moves the cursor
ExportReport export_contract(const std::string &prod_data, const std::string &staging, const std::string &watch_file, Ts now,
                             const std::string &host_in) {
  ExportReport rep;
  std::string why;
  if(!with_lock(staging + "/.osa_export/export", [&] { rep = export_locked(prod_data, staging, watch_file, now, host_in); }, &why)) rep.error = why;
  return rep;
}

}  // namespace osa::news
