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

// news_store.cpp - see news_store.h
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_store.h"

#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>

namespace osan {

namespace {

bool exists(const std::string &p) {
  struct stat st;
  return stat(p.c_str(), &st) == 0;
}

void makedirs(const std::string &p) {
  if (p.empty() || exists(p)) return;
  size_t slash = p.find_last_of('/');
  if (slash != std::string::npos && slash > 0) makedirs(p.substr(0, slash));
  mkdir(p.c_str(), 0777);
}

std::string abspath(const std::string &in) {
  std::string p = in;
  if (!p.empty() && p[0] == '~') {
    const char *h = std::getenv("HOME");
    if (h && (p.size() == 1 || p[1] == '/')) p = std::string(h) + p.substr(1);
  }
  if (p.empty() || p[0] != '/') {
    char buf[4096];
    if (getcwd(buf, sizeof buf)) p = std::string(buf) + "/" + p;
  }
  std::vector<std::string> parts;
  std::stringstream ss(p);
  std::string part;
  while (std::getline(ss, part, '/')) {
    if (part.empty() || part == ".") continue;
    if (part == "..") {
      if (!parts.empty()) parts.pop_back();
      continue;
    }
    parts.push_back(part);
  }
  std::string out;
  for (auto &x : parts) out += "/" + x;
  return out.empty() ? "/" : out;
}

std::string dirname_of(const std::string &p) {
  size_t s = p.find_last_of('/');
  if (s == std::string::npos) return "";
  if (s == 0) return "/";
  return p.substr(0, s);
}

bool is_day(const std::string &d) {
  if (d.size() != 10) return false;
  for (size_t i = 0; i < 10; ++i) {
    if (i == 4 || i == 7) {
      if (d[i] != '-') return false;
    } else if (d[i] < '0' || d[i] > '9') {
      return false;
    }
  }
  return true;
}

bool read_all(const std::string &path, std::string &out) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return false;
  std::ostringstream ss;
  ss << in.rdbuf();
  out = ss.str();
  return true;
}

bool truthy(const ojson &v) {
  switch (v.type()) {
    case ojson::value_t::null: return false;
    case ojson::value_t::boolean: return v.get<bool>();
    case ojson::value_t::number_integer: return v.get<long long>() != 0;
    case ojson::value_t::number_unsigned: return v.get<unsigned long long>() != 0;
    case ojson::value_t::number_float: return v.get<double>() != 0;
    case ojson::value_t::string: return !v.get_ref<const std::string &>().empty();
    case ojson::value_t::array:
    case ojson::value_t::object: return !v.empty();
    default: return false;
  }
}

std::string time_of(const ojson &i) {
  if (!i.is_object()) return "";
  auto it = i.find("time");
  if (it == i.end() || !truthy(*it) || !it->is_string()) return "";
  return it->get<std::string>();
}

const char *INDEX_FIELDS[] = {"id", "time", "title", "summary", "url", "publisher", "publishers", "apis", "kind",
                              "tags", "symbols", "rating", "rating_rule", "rating_conf", "subjects",
                              "symbol_ratings"};

ojson compact(const ojson &item) {
  ojson out = ojson::object();
  for (const char *k : INDEX_FIELDS) {
    auto it = item.find(k);
    if (it == item.end()) continue;
    const ojson &v = *it;
    if (v.is_null() || (v.is_string() && v.get_ref<const std::string &>().empty()) || (v.is_array() && v.empty()))
      continue;
    // 12/05/2026 (disk, personal): the by_symbol copy keeps the count of the item's symbols, not the list (a Motley Fool
    // item lists ~200; the lists were 65% of by_symbol). The toxicity check reads symbols_n; the day files and the
    // news database keep the full list
    if (std::strcmp(k, "symbols") == 0) {
      out["symbols_n"] = v.is_array() ? (long)v.size() : 1L;
      continue;
    }
    out[k] = v;
  }
  auto s = item.find("subjects");
  if (s != item.end() && !s->is_null()) out["subjects"] = *s;
  auto sm = out.find("summary");
  if (sm != out.end() && truthy(*sm) && sm->is_string() && py_len(sm->get<std::string>()) > 240) {
    // summary[:237].rstrip() + '...' (characters)
    std::string t = sm->get<std::string>();
    size_t cps = 0, i = 0;
    while (i < t.size() && cps < 237) {
      ++i;
      while (i < t.size() && ((unsigned char)t[i] & 0xC0) == 0x80) ++i;
      ++cps;
    }
    out["summary"] = py_strip("x" + t.substr(0, i)).substr(1) + "...";
  }
  return out;
}

void write_json_file(const std::string &path, const ojson &doc) {
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  std::string data = dumps_compact(doc);
  FILE *f = std::fopen(tmp.c_str(), "w");
  if (!f) throw std::runtime_error("cannot write " + tmp + ": " + std::strerror(errno));
  std::fwrite(data.data(), 1, data.size(), f);
  std::fclose(f);
  if (std::rename(tmp.c_str(), path.c_str()) != 0) throw std::runtime_error("cannot replace " + path);
}

struct FileLock {
  int fd = -1;
  // with a progress callback the lock is tried every 0.2 s and progress() runs between the tries (the caller's
  // heartbeat goes on while another writer holds the lock); without one, one blocking flock
  explicit FileLock(const std::string &path, const std::function<void()> &progress = nullptr) {
    fd = open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
    if (fd < 0) return;
    if (!progress) {
      while (flock(fd, LOCK_EX) != 0 && errno == EINTR) {
      }
      return;
    }
    while (flock(fd, LOCK_EX | LOCK_NB) != 0) {
      if (errno != EWOULDBLOCK && errno != EINTR) break;
      progress();
      usleep(200000);
    }
  }
  ~FileLock() {
    if (fd >= 0) {
      flock(fd, LOCK_UN);
      close(fd);
    }
  }
};

}  // namespace

std::string data_dir_default() {
  for (const char *v : {"OSA_CORE_MAIN_DATA", "OSA_DATA", "OSAdata"}) {
    const char *e = std::getenv(v);
    if (e && *e) return e;
  }
  const char *h = std::getenv("HOME");
  return std::string(h ? h : "") + "/osa_data";
}

bool write_all_beating(int fd, const std::string &data, double timeout_sec, const std::function<void()> &beat,
                       std::string &error) {
  int fl = fcntl(fd, F_GETFL);
  if (fl >= 0 && !(fl & O_NONBLOCK)) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
  auto deadline = std::chrono::steady_clock::now() + std::chrono::duration<double>(timeout_sec);
  size_t off = 0;
  while (off < data.size()) {
    ssize_t n = ::write(fd, data.data() + off, data.size() - off);
    if (n > 0) {
      off += static_cast<size_t>(n);
      continue;
    }
    if (n < 0 && errno == EINTR) continue;
    if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK) {
      error = std::string("write failed: ") + std::strerror(errno);
      return false;
    }
    if (std::chrono::steady_clock::now() > deadline) {
      error = "write failed: the child read nothing for " + std::to_string(static_cast<long>(timeout_sec)) + "s";
      return false;
    }
    struct pollfd pf{fd, POLLOUT, 0};
    ::poll(&pf, 1, 1000);
    if (beat) beat();
  }
  return true;
}

std::string news_root(const std::string &data) { return (data.empty() ? data_dir_default() : data) + "/news"; }

std::string news_tree(const std::string &news_dir, const std::string &name) {
  std::string nd = abspath(news_dir);
  std::string data = dirname_of(nd);
  std::string fresh = data + "/db/news/" + name, old = nd + "/" + name;
  if (exists(fresh)) return fresh;
  if (exists(old)) return old;
  return fresh;
}

std::string safe_symbol(const std::string &symbol) {
  std::string s = py_upper(symbol), out;
  // re.sub(r'[^A-Z0-9.\-^]', '_', s): one '_' per character
  size_t i = 0;
  while (i < s.size()) {
    unsigned char c = s[i];
    size_t len = 1;
    if (c >= 0x80) {
      while (i + len < s.size() && ((unsigned char)s[i + len] & 0xC0) == 0x80) ++len;
    }
    bool keep = len == 1 && ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '^');
    out.push_back(keep ? (char)c : '_');
    i += len;
  }
  return out;
}

Store::Store(const std::string &root_in, int kd, int mps)
    : keep_days(kd), max_per_symbol(mps), root(root_in.empty() ? news_root("") : root_in),
      companies_(dirname_of(abspath(root_in.empty() ? news_root("") : root_in))) {
  store_dir = news_tree(root, "store");
  index_dir = news_tree(root, "by_symbol");
}

std::string Store::day_path(const std::string &d) const { return store_dir + "/" + d + "/news.jsonl"; }

Store::Day &Store::day(const std::string &d) {
  Day &rec = days_[d];
  std::string path = day_path(d);
  struct stat st;
  if (stat(path.c_str(), &st) != 0) return rec;
  long size = (long)st.st_size;
  if (size < rec.size) {
    rec.size = 0;
    rec.items.clear();
  }
  if (size > rec.size) {
    // read in pieces (a day file is up to ~100 MB of merge lines): each piece up to its last \n, the rest carried;
    // the same lines and places as reading the whole tail at once
    std::ifstream in(path, std::ios::binary);
    in.seekg(rec.size);
    std::string data, piece(8 << 20, '\0');
    long base = rec.size;                 // the file offset of data[0]
    while (in) {
      in.read(&piece[0], (std::streamsize)piece.size());
      std::streamsize got = in.gcount();
      if (got <= 0) break;
      data.append(piece, 0, (size_t)got);
      size_t end = data.rfind('\n');
      if (end == std::string::npos) continue;
      ++end;
      // bytes.splitlines(): \n, \r\n and \r end a line
      size_t i = 0;
      while (i < end) {
        size_t j = i;
        while (j < end && data[j] != '\n' && data[j] != '\r') ++j;
        size_t start = i, len = j - i;
        if (j < end && data[j] == '\r' && j + 1 < end && data[j + 1] == '\n') ++j;
        i = j + 1;
        if (++lines_read_ % 2000 == 0) tick();
        try {
          ojson item = ojson::parse(data.begin() + start, data.begin() + start + len);
          if (!item.is_object() || !item.contains("id") || !item["id"].is_string()) continue;
          rec.items[item["id"].get<std::string>()] = Loc{base + (long)start, (long)len};
        } catch (...) {
          continue;
        }
      }
      data.erase(0, end);
      base += (long)end;
      rec.size = base;
    }
  }
  return rec;
}

std::optional<ojson> Store::item_at(const std::string &d, const Loc &loc) {
  std::string line((size_t)loc.len, '\0');
  int fd = open(day_path(d).c_str(), O_RDONLY | O_CLOEXEC);
  if (fd < 0) return std::nullopt;
  long got = 0;
  while (got < loc.len) {
    ssize_t r = pread(fd, &line[(size_t)got], (size_t)(loc.len - got), loc.off + got);
    if (r <= 0) break;
    got += r;
  }
  close(fd);
  if (got != loc.len) return std::nullopt;
  try {
    return ojson::parse(line);
  } catch (...) {
    return std::nullopt;
  }
}

// store.symbol_only: a merge that changed nothing but the symbols (and what follows from them)
static bool symbol_only(const ojson &old, const ojson &nw) {
  static const std::set<std::string> SYM{"symbols", "subjects", "symbol_ratings"};
  static const ojson none;
  auto get = [](const ojson &o, const std::string &k) -> const ojson & {
    auto it = o.find(k);
    return it == o.end() ? none : *it;
  };
  std::set<std::string> keys;
  for (auto it = old.begin(); it != old.end(); ++it) keys.insert(it.key());
  for (auto it = nw.begin(); it != nw.end(); ++it) keys.insert(it.key());
  bool sym_changed = false;
  for (auto &k : keys) {
    bool same = get(old, k) == get(nw, k);
    if (SYM.count(k)) sym_changed = sym_changed || !same;
    else if (!same) return false;
  }
  return sym_changed;
}

AddStats Store::add(std::vector<ojson> items_in) {
  AddStats stats;
  std::string oldest = utc_strftime(utc_now() - keep_days * 86400.0, "%Y-%m-%dT%H:%M:%SZ");
  std::vector<ojson> items;
  for (auto &i : items_in) {
    if (!i.is_object()) continue;
    auto id = i.find("id"), t = i.find("time");
    if (id == i.end() || !truthy(*id) || t == i.end() || !truthy(*t)) continue;
    items.push_back(std::move(i));
  }
  std::vector<ojson> kept;
  for (auto &i : items)
    if (i["time"].is_string() && i["time"].get<std::string>() >= oldest) kept.push_back(std::move(i));
  stats.too_old = (int)(items.size() - kept.size());
  if (kept.empty()) return stats;
  double now = utc_now();
  makedirs(store_dir);
  FileLock lock(store_dir + "/.lock", progress);
  std::vector<std::string> day_order;
  std::map<std::string, std::vector<ojson>> lines;
  std::map<std::string, std::map<std::string, size_t>> pending;   // day -> id -> its last item in lines[day]
  std::vector<ojson> changed, out;    // written now; written or held (the stats)
  size_t done = 0;
  for (auto &item : kept) {
    if (++done % 25 == 0) tick();
    std::optional<double> ts = parse_iso(item["time"].get<std::string>());
    if (!ts) continue;
    item["subjects"] = subjects(item, companies_);
    set_symbol_ratings(item, companies_);
    std::string d = et_day(*ts);
    Day &rec = day(d);
    std::string id = item["id"].is_string() ? item["id"].get<std::string>() : item["id"].dump();
    // the item as stored: this call's own (not written yet), else the day file's last line of the id
    std::optional<ojson> stored;
    auto pd = pending.find(d);
    if (pd != pending.end() && pd->second.count(id)) {
      stored = lines[d][pd->second[id]];
    } else {
      auto loc = rec.items.find(id);
      if (loc != rec.items.end()) stored = item_at(d, loc->second);
    }
    std::optional<ojson> old = current(id, stored);       // a held merge first
    ojson nw;
    bool is_new;
    if (!old) {
      nw = item;
      is_new = true;
    } else {
      auto m = merge(*old, item);
      if (!m.second) continue;
      nw = std::move(m.first);
      rate_apply(nw);
      nw["subjects"] = subjects(nw, companies_);
      set_symbol_ratings(nw, companies_);
      is_new = false;
    }
    out.push_back(nw);
    if (is_new) stats.new_items++;
    else stats.merged++;
    if (!is_new && merge_batch_sec > 0 && symbol_only(*old, nw)) {
      auto h = held_.find(id);
      double since = h != held_.end() ? h->second.since : now;
      if (h == held_.end()) held_order_.push_back(id);
      Held &x = held_[id];
      x.day = d;
      x.item = nw;
      x.has_base = stored.has_value();
      x.base = stored ? *stored : ojson();
      x.since = since;
      continue;
    }
    drop_held(id);                    // this line carries the held symbols with it
    if (!lines.count(d)) day_order.push_back(d);
    pending[d][id] = lines[d].size();
    lines[d].push_back(nw);
    changed.push_back(nw);
  }
  write_lines(day_order, lines, changed);
  flush_locked(now, false);
  if (!out.empty()) {
    for (auto &i : out)
      if (i.contains("symbols") && i["symbols"].is_array())
        for (auto &s : i["symbols"])
          if (s.is_string()) stats.symbols.insert(s.get<std::string>());
    stats.items = out;
  }
  return stats;
}

std::optional<ojson> Store::current(const std::string &id, const std::optional<ojson> &stored) {
  auto it = held_.find(id);
  if (it == held_.end()) return stored;
  Held &h = it->second;
  if (!stored || (h.has_base && *stored == h.base)) return h.item;
  auto m = merge(*stored, h.item);          // another writer's newer line: the held symbols merged onto it
  ojson j = std::move(m.first);
  if (m.second) {
    rate_apply(j);
    j["subjects"] = subjects(j, companies_);
    set_symbol_ratings(j, companies_);
  }
  h.base = *stored;
  h.has_base = true;
  h.item = j;
  return j;
}

void Store::drop_held(const std::string &id) {
  if (!held_.erase(id)) return;
  held_order_.erase(std::find(held_order_.begin(), held_order_.end(), id));
}

int Store::flush(bool force) {
  if (held_.empty()) return 0;
  double now = utc_now();
  bool due = force;
  for (auto &kv : held_)
    if (now - kv.second.since >= merge_batch_sec) due = true;
  if (!due) return 0;
  makedirs(store_dir);
  FileLock lock(store_dir + "/.lock", progress);
  return flush_locked(now, force);
}

int Store::flush_locked(double now, bool force) {
  std::vector<std::string> day_order;
  std::map<std::string, std::vector<ojson>> lines;
  std::vector<ojson> changed;
  std::vector<std::string> ids;
  for (auto &id : held_order_)
    if (force || now - held_[id].since >= merge_batch_sec) ids.push_back(id);
  for (auto &id : ids) {
    std::string d = held_[id].day;
    Day &rec = day(d);
    std::optional<ojson> stored;
    auto loc = rec.items.find(id);
    if (loc != rec.items.end()) stored = item_at(d, loc->second);
    std::optional<ojson> item = current(id, stored);
    drop_held(id);
    if (stored && *item == *stored) continue;          // another writer's line has it all already
    if (!lines.count(d)) day_order.push_back(d);
    lines[d].push_back(*item);
    changed.push_back(*item);
  }
  write_lines(day_order, lines, changed);
  return (int)changed.size();
}

void Store::write_lines(const std::vector<std::string> &day_order, std::map<std::string, std::vector<ojson>> &lines,
                        const std::vector<ojson> &changed) {
  for (auto &d : day_order) {
    std::string path = store_dir + "/" + d + "/news.jsonl";
    makedirs(store_dir + "/" + d);
    std::string data;
    std::vector<std::pair<std::string, Loc>> placed;    // each line's id and place in data
    for (auto &r : lines[d]) {
      std::string line = dumps_item(r);
      placed.push_back({r["id"].is_string() ? r["id"].get<std::string>() : r["id"].dump(),
                        Loc{(long)data.size(), (long)line.size()}});
      data += line + "\n";
    }
    FILE *f = std::fopen(path.c_str(), "ab");
    if (!f) throw std::runtime_error("cannot append to " + path + ": " + std::strerror(errno));
    std::fseek(f, 0, SEEK_END);
    long start = std::ftell(f);
    if (start > 0) {
      FILE *c = std::fopen(path.c_str(), "rb");
      if (c) {
        std::fseek(c, -1, SEEK_END);
        int last = std::fgetc(c);
        std::fclose(c);
        if (last != '\n') {
          data = "\n" + data;
          for (auto &p : placed) p.second.off += 1;
        }
      }
    }
    std::fwrite(data.data(), 1, data.size(), f);
    std::fclose(f);
    Day &rec = days_[d];
    if (rec.size == start) {
      // read up to here: the places of this call's lines (later lines of an id win)
      rec.size = start + (long)data.size();
      for (auto &p : placed) rec.items[p.first] = Loc{start + p.second.off, p.second.len};
    }
    // else another writer appended since the last read: the next day() reads its lines and these
  }
  if (!changed.empty()) {
    index(changed);
    FILE *f = std::fopen((store_dir + "/last_write").c_str(), "w");
    if (f) {
      std::fprintf(f, "%.0f\n", utc_now());
      std::fclose(f);
    }
  }
}

// 12/04/2026 (disk): the symbols an item is filed under in by_symbol. With index_max_symbols > 0, an item that names
// more symbols than that (a Motley Fool article lists ~200 tickers; on 12/04 such items were 93% of the by_symbol
// writes, ~2.4 GB rewritten an hour) is filed only under its subjects that are among its symbols. 0: every symbol.
std::vector<std::string> Store::index_symbols(const ojson &item) const {
  std::vector<std::string> out;
  if (!item.contains("symbols") || !item["symbols"].is_array()) return out;
  const ojson &syms = item["symbols"];
  bool cap = index_max_symbols > 0 && (long)syms.size() > (long)index_max_symbols;
  std::set<std::string> subj;
  if (cap) {
    auto s = item.find("subjects");
    if (s != item.end() && s->is_array())
      for (auto &x : *s) subj.insert(x.is_string() ? x.get<std::string>() : x.dump());
  }
  for (auto &s : syms) {
    std::string sym = s.is_string() ? s.get<std::string>() : s.dump();
    if (!cap || subj.count(sym)) out.push_back(sym);
  }
  return out;
}

void Store::index(const std::vector<ojson> &items) {
  std::vector<std::string> order;
  std::map<std::string, std::vector<ojson>> by_symbol;
  for (auto &item : items) {
    std::vector<std::string> syms = index_symbols(item);
    if (syms.empty()) continue;
    ojson c = compact(item);                           // once per item, not once per symbol
    for (auto &sym : syms) {
      if (!by_symbol.count(sym)) order.push_back(sym);
      by_symbol[sym].push_back(c);
    }
  }
  makedirs(index_dir);
  std::string cutoff = utc_strftime(utc_now() - keep_days * 86400.0, "%Y-%m-%dT%H:%M:%SZ");
  for (auto &symbol : order) {
    tick();
    std::string path = index_dir + "/" + safe_symbol(symbol) + ".json";
    ojson doc;
    std::string text;
    bool ok = false;
    if (read_all(path, text)) {
      try {
        doc = ojson::parse(text);
        ok = true;
      } catch (...) {
      }
    }
    if (!ok) doc = ojson{{"symbol", symbol}, {"items", ojson::array()}};
    // {i['id']: i for i in doc.get('items') or [] if i.get('id')}, then the new ones (a known id keeps its place)
    std::vector<std::string> ids;
    std::map<std::string, ojson> merged;
    if (doc.is_object() && doc.contains("items") && doc["items"].is_array())
      for (auto &i : doc["items"]) {
        if (!i.is_object() || !i.contains("id") || !truthy(i["id"])) continue;
        std::string id = i["id"].is_string() ? i["id"].get<std::string>() : i["id"].dump();
        if (!merged.count(id)) ids.push_back(id);
        merged[id] = i;
      }
    for (auto &i : by_symbol[symbol]) {
      std::string id = i["id"].is_string() ? i["id"].get<std::string>() : i["id"].dump();
      if (!merged.count(id)) ids.push_back(id);
      merged[id] = i;
    }
    std::vector<ojson> keep;
    for (auto &id : ids)
      if (time_of(merged[id]) >= cutoff) keep.push_back(merged[id]);
    std::stable_sort(keep.begin(), keep.end(), [](const ojson &a, const ojson &b) { return time_of(a) > time_of(b); });
    if ((int)keep.size() > max_per_symbol) keep.resize(std::max(0, max_per_symbol));
    // 12/04/2026 (disk): the same items as the file has (a merge that changed nothing this symbol's file keeps):
    // not written again. Only "updated" would change, and no reader uses it
    if (ok && doc.is_object() && doc.contains("items") && doc["items"].is_array() && doc["items"].size() == keep.size() &&
        std::equal(keep.begin(), keep.end(), doc["items"].begin())) {
      index_skipped++;
      continue;
    }
    ojson out = ojson::object();
    out["symbol"] = symbol;
    out["updated"] = utc_strftime(utc_now(), "%Y-%m-%dT%H:%M:%SZ");
    out["items"] = std::move(keep);
    write_json_file(path, out);
    index_written++;
  }
}

namespace {

void remove_tree(const std::string &path) {
  struct stat st;
  if (lstat(path.c_str(), &st) != 0) return;
  if (S_ISDIR(st.st_mode)) {
    if (DIR *d = opendir(path.c_str())) {
      std::vector<std::string> names;
      while (struct dirent *e = readdir(d))
        if (std::strcmp(e->d_name, ".") && std::strcmp(e->d_name, "..")) names.push_back(e->d_name);
      closedir(d);
      for (auto &n : names) remove_tree(path + "/" + n);
    }
    rmdir(path.c_str());
  } else {
    unlink(path.c_str());
  }
}

// A day file's items as Store._day reads them: each id's LAST line, the ids in the order they first appear (a
// Python dict); a torn last line (no newline yet) is left out
std::vector<ojson> day_items_ordered(const std::string &path) {
  std::vector<ojson> out;
  std::string data;
  if (!read_all(path, data)) return out;
  size_t end = data.rfind('\n');
  if (end == std::string::npos) return out;
  ++end;
  std::map<std::string, size_t> place;
  size_t i = 0;
  while (i < end) {
    size_t j = i;
    while (j < end && data[j] != '\n' && data[j] != '\r') ++j;
    size_t start = i, len = j - i;
    if (j < end && data[j] == '\r' && j + 1 < end && data[j + 1] == '\n') ++j;
    i = j + 1;
    try {
      ojson item = ojson::parse(data.begin() + start, data.begin() + start + len);
      if (!item.is_object() || !item.contains("id") || !item["id"].is_string()) continue;
      std::string id = item["id"].get<std::string>();
      auto p = place.find(id);
      if (p == place.end()) {
        place[id] = out.size();
        out.push_back(std::move(item));
      } else {
        out[p->second] = std::move(item);
      }
    } catch (...) {
      continue;
    }
  }
  return out;
}

}  // namespace

ojson Store::rebuild() {
  flush(true);                          // the held merges first: the files are what the rebuild reads
  makedirs(store_dir);
  FileLock lock(store_dir + "/.lock", progress);
  days_.clear();
  std::string first = et_day(utc_now() - keep_days * 86400.0);
  std::vector<std::string> days;
  if (DIR *d = opendir(store_dir.c_str())) {
    while (struct dirent *e = readdir(d))
      if (is_day(e->d_name)) days.push_back(e->d_name);
    closedir(d);
  }
  std::sort(days.begin(), days.end());
  std::vector<std::string> order;
  std::map<std::string, std::vector<ojson>> by_symbol;
  long n = 0;
  for (auto &d : days) {
    if (d < first) continue;
    tick();
    for (auto &item : day_items_ordered(day_path(d))) {
      if (++n % 2000 == 0) tick();
      item["subjects"] = subjects(item, companies_);      // items stored before subjects too
      set_symbol_ratings(item, companies_);                 // and before symbol_ratings
      std::vector<std::string> syms = index_symbols(item);
      if (syms.empty()) continue;
      ojson c = compact(item);
      for (auto &sym : syms) {
        if (!by_symbol.count(sym)) order.push_back(sym);
        by_symbol[sym].push_back(c);
      }
    }
  }
  remove_tree(index_dir);
  makedirs(index_dir);
  for (auto &symbol : order) {
    auto &items = by_symbol[symbol];
    std::stable_sort(items.begin(), items.end(), [](const ojson &a, const ojson &b) { return time_of(a) > time_of(b); });
    if ((int)items.size() > max_per_symbol) items.resize(std::max(0, max_per_symbol));
    ojson out = ojson::object();
    out["symbol"] = symbol;
    out["updated"] = utc_strftime(utc_now(), "%Y-%m-%dT%H:%M:%SZ");
    out["items"] = items;
    write_json_file(index_dir + "/" + safe_symbol(symbol) + ".json", out);
  }
  ojson res = ojson::object();
  res["items"] = n;
  res["symbols"] = by_symbol.size();
  return res;
}

std::optional<double> Store::last_write() {
  struct stat st;
  if (stat((store_dir + "/last_write").c_str(), &st) != 0) return std::nullopt;
  return st.st_mtim.tv_sec + st.st_mtim.tv_nsec * 1e-9;
}

ojson Store::stats() {
  std::vector<std::string> days;
  if (DIR *d = opendir(store_dir.c_str())) {
    while (struct dirent *e = readdir(d))
      if (is_day(e->d_name)) days.push_back(e->d_name);
    closedir(d);
  }
  std::sort(days.begin(), days.end());
  std::string today = et_day(utc_now());
  long symbols = 0;
  if (DIR *d = opendir(index_dir.c_str())) {
    while (struct dirent *e = readdir(d))
      if (std::strcmp(e->d_name, ".") && std::strcmp(e->d_name, "..")) ++symbols;
    closedir(d);
  }
  ojson out = ojson::object();
  out["days"] = days.size();
  out["first_day"] = days.empty() ? ojson() : ojson(days.front());
  out["last_day"] = days.empty() ? ojson() : ojson(days.back());
  bool has_today = std::find(days.begin(), days.end(), today) != days.end();
  out["today_items"] = has_today ? day(today).items.size() : 0;
  out["symbols"] = symbols;
  auto lw = last_write();
  out["last_write"] = lw ? ojson(*lw) : ojson();
  return out;
}

}  // namespace osan
