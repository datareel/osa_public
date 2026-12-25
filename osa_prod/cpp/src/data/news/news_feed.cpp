// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_feed.h"

#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>

#include "json_io.h"
#include "news_item.h"

namespace fs = std::filesystem;

namespace osa::news {

namespace {

const std::set<std::string> kValueOptions = {"--since", "--hours", "--symbols", "--apis", "--kinds", "--cursor", "--limit"};

// Python's str.strip() for ASCII white space
std::string pstrip(const std::string &s) {
  size_t a = 0, b = s.size();
  while(a < b && std::isspace(static_cast<unsigned char>(s[a]))) a++;
  while(b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) b--;
  return s.substr(a, b - a);
}
std::vector<std::string> split_csv(const std::string &s) {
  std::vector<std::string> out;
  size_t i = 0;
  while(true) {
    size_t j = s.find(',', i);
    out.push_back(s.substr(i, j == std::string::npos ? std::string::npos : j - i));
    if(j == std::string::npos) break;
    i = j + 1;
  }
  return out;
}
bool all_digits(const std::string &s, size_t a, size_t n) {
  if(a + n > s.size()) return false;
  for(size_t i = a; i < a + n; i++)
    if(!std::isdigit(static_cast<unsigned char>(s[i]))) return false;
  return true;
}
int num(const std::string &s, size_t a, size_t n) { return std::atoi(s.substr(a, n).c_str()); }
long days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  const long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = static_cast<unsigned>(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<long>(doe) - 719468;
}
// float as Python's float(): the whole text (white space around it allowed), else false
bool py_float_text(const std::string &t, double &v) {
  std::string s = pstrip(t);
  if(s.empty()) return false;
  char *end = nullptr;
  v = std::strtod(s.c_str(), &end);
  return end && *end == 0;
}
bool py_int_text(const std::string &t, long long &v) {
  std::string s = pstrip(t);
  if(s.empty()) return false;
  char *end = nullptr;
  v = std::strtoll(s.c_str(), &end, 10);
  return end && *end == 0;
}
// the UTC seconds' ISO text, floored (the old OSA news_items iso: "%Y-%m-%dT%H:%M:%SZ")
std::string iso_floor(double t) { return iso_utc(static_cast<Ts>(std::floor(t))); }

}  // namespace

bool parse_iso_utc(const std::string &text, double &out) {
  std::string t = text;
  if(!(t.size() >= 10 && all_digits(t, 0, 4) && t[4] == '-' && all_digits(t, 5, 2) && t[7] == '-' && all_digits(t, 8, 2)))
    return false;
  int y = num(t, 0, 4), mo = num(t, 5, 2), d = num(t, 8, 2);
  static const int mdays[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  bool leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
  if(y < 1 || mo < 1 || mo > 12 || d < 1 || d > mdays[mo - 1] + (mo == 2 && leap ? 1 : 0)) return false;
  int h = 0, mi = 0, sec = 0;
  double frac = 0, off = 0;
  size_t p = 10;
  if(p < t.size()) {
    if(t[p] != 'T' && t[p] != ' ') return false;
    p++;
    if(p + 5 > t.size() || !all_digits(t, p, 2) || t[p + 2] != ':' || !all_digits(t, p + 3, 2)) return false;
    h = num(t, p, 2);
    mi = num(t, p + 3, 2);
    p += 5;
    if(p < t.size() && t[p] == ':') {
      if(!all_digits(t, p + 1, 2)) return false;
      sec = num(t, p + 1, 2);
      p += 3;
      if(p < t.size() && (t[p] == '.' || t[p] == ',')) {
        size_t q = p + 1;
        while(q < t.size() && std::isdigit(static_cast<unsigned char>(t[q]))) q++;
        if(q == p + 1) return false;
        frac = std::atof(("0." + t.substr(p + 1, q - p - 1)).c_str());
        p = q;
      }
    }
    if(h > 23 || mi > 59 || sec > 59) return false;
    if(p < t.size()) {
      if(t[p] == 'Z' && p + 1 == t.size()) {
        p++;
      } else if(t[p] == '+' || t[p] == '-') {
        if(!all_digits(t, p + 1, 2) || p + 3 >= t.size() || t[p + 3] != ':' || !all_digits(t, p + 4, 2) || p + 6 != t.size())
          return false;
        off = (t[p] == '-' ? -1 : 1) * (num(t, p + 1, 2) * 3600.0 + num(t, p + 4, 2) * 60.0);
        p = t.size();
      } else {
        return false;
      }
    }
  }
  if(p != t.size()) return false;
  out = static_cast<double>(days_from_civil(y, mo, d)) * 86400.0 + h * 3600 + mi * 60 + sec + frac - off;
  return true;
}

bool parse_feed_args(const std::vector<std::string> &args, FeedOptions &o, std::string &error) {
  std::vector<std::string> pos;
  std::map<std::string, std::string> opt;
  for(size_t i = 0; i < args.size(); i++) {
    const std::string &s = args[i];
    if(s.size() > 2 && s.rfind("--", 0) == 0) {
      size_t eq = s.find('=');
      std::string k = eq == std::string::npos ? s : s.substr(0, eq);
      if(!kValueOptions.count(k)) {
        error = "unrecognized arguments: " + s;
        return false;
      }
      if(eq != std::string::npos) opt[k] = s.substr(eq + 1);
      else if(i + 1 < args.size()) opt[k] = args[++i];
      else {
        error = "argument " + k + ": expected one argument";
        return false;
      }
    } else {
      pos.push_back(s);
    }
  }
  if(!pos.empty()) {
    error = "unrecognized arguments: " + pos[0];
    return false;
  }
  o = FeedOptions();
  o.since = opt.count("--since") ? opt["--since"] : "";
  o.hours = opt.count("--hours") ? opt["--hours"] : "";
  o.symbols = opt["--symbols"];
  o.apis = opt["--apis"];
  o.kinds = opt["--kinds"];
  o.cursor = opt["--cursor"];
  o.limit = opt.count("--limit") ? opt["--limit"] : "";
  o.has_hours = opt.count("--hours") > 0;
  o.has_limit = opt.count("--limit") > 0;
  return true;
}

int run_feed(const std::string &items_dir, const FeedOptions &o, double now, std::ostream &out, std::string &error) {
  double hours = 24;
  if(o.has_hours && !py_float_text(o.hours, hours)) {
    error = "argument --hours: invalid float value: '" + o.hours + "'";
    return 2;
  }
  double since = now - hours * 3600.0;
  if(!o.since.empty()) {
    double t = 0;
    bool ok = parse_iso_utc(o.since, t);
    if(!ok) {
      char *end = nullptr;
      double v = std::strtod(o.since.c_str(), &end);
      if(end && *end == 0 && v > 0) {
        t = v;
        ok = true;
      }
    }
    if(!ok) {
      error = "--since: an ISO time (2026-12-02T14:00:00Z) or Unix seconds, not " + o.since;
      return 2;
    }
    since = t;
  }
  long long limit = 0;
  if(o.has_limit && !py_int_text(o.limit, limit)) {
    error = "argument --limit: invalid int value: '" + o.limit + "'";
    return 2;
  }
  std::set<std::string> symbols, apis, kinds;
  for(const auto &s : split_csv(o.symbols))
    if(!pstrip(s).empty()) symbols.insert(upper(pstrip(s)));
  for(const auto &s : split_csv(o.apis))
    if(!pstrip(s).empty()) apis.insert(pstrip(s));
  for(const auto &s : split_csv(o.kinds))
    if(!pstrip(s).empty()) kinds.insert(pstrip(s));
  const std::string first_day = et_day(static_cast<Ts>(std::floor(since - 86400.0)));

  // the cursor: {"files": {day: {"ino": n, "off": n}}, "version": 1, "updated": iso}
  nlohmann::ordered_json cursor = nlohmann::ordered_json::object();
  bool have_cursor = false;
  if(!o.cursor.empty()) {
    std::string text;
    if(read_text(o.cursor, text)) {
      try {
        cursor = nlohmann::ordered_json::parse(text);
        have_cursor = cursor.is_object() && cursor.contains("files");
      } catch(...) {
        have_cursor = false;
      }
    }
    if(!have_cursor) cursor = nlohmann::ordered_json::object();
    if(!cursor.contains("files") || !cursor["files"].is_object()) cursor["files"] = nlohmann::ordered_json::object();
    cursor["version"] = 1;
  }

  std::vector<std::string> days;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(items_dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() == 16 && n[4] == '-' && n[7] == '-' && n.compare(10, 6, ".jsonl") == 0 && e.is_regular_file())
      days.push_back(n.substr(0, 10));
  }
  std::sort(days.begin(), days.end());

  struct Seen {
    long long seq = 0;
    std::string line, time;
    nlohmann::ordered_json item;
  };
  std::map<std::string, Seen> latest;   // id -> its last line
  long long seq = 0;
  nlohmann::ordered_json next_files = nlohmann::ordered_json::object();
  for(const std::string &day : days) {
    std::string path = (fs::path(items_dir) / (day + ".jsonl")).string();
    struct stat st;
    if(::stat(path.c_str(), &st) != 0) continue;
    long long off = 0;
    if(!o.cursor.empty()) {
      const auto &files = cursor["files"];
      if(files.contains(day) && files[day].is_object() && files[day].value("ino", -1LL) == static_cast<long long>(st.st_ino) &&
         files[day].value("off", 0LL) <= static_cast<long long>(st.st_size))
        off = files[day].value("off", 0LL);
      else if(day < first_day && !files.contains(day))
        off = static_cast<long long>(st.st_size);   // first sight of an older day: not news to this reader
    } else if(day < first_day) {
      continue;
    }
    long long end = off;
    if(off < static_cast<long long>(st.st_size)) {
      std::ifstream f(path, std::ios::binary);
      f.seekg(off);
      std::string line;
      long long p = off;
      while(std::getline(f, line)) {
        if(f.eof()) break;   // no newline at the end: the writer is still writing it
        p += static_cast<long long>(line.size()) + 1;
        end = p;
        if(line.empty()) continue;
        nlohmann::ordered_json item;
        try {
          item = nlohmann::ordered_json::parse(line);
        } catch(...) {
          continue;
        }
        if(!item.is_object() || !item.contains("id") || !item["id"].is_string()) continue;
        Seen s;
        s.seq = seq++;
        s.line = line;
        s.time = item.contains("time") && item["time"].is_string() ? item["time"].get<std::string>() : "";
        s.item = std::move(item);
        latest[s.item["id"].get<std::string>()] = std::move(s);
      }
    }
    if(!o.cursor.empty()) next_files[day] = nlohmann::ordered_json{{"ino", static_cast<long long>(st.st_ino)}, {"off", end}};
  }

  const std::string since_iso = iso_floor(since);
  bool by_time = o.cursor.empty() || !have_cursor || !o.since.empty() || !o.hours.empty();
  std::vector<const Seen *> ordered;
  for(const auto &kv : latest) ordered.push_back(&kv.second);
  std::sort(ordered.begin(), ordered.end(), [](const Seen *a, const Seen *b) { return a->seq < b->seq; });
  std::vector<const Seen *> picked;
  for(const Seen *s : ordered) {
    const auto &i = s->item;
    if(by_time && s->time < since_iso) continue;
    auto any_in = [&](const char *key, const std::set<std::string> &want, bool up) {
      if(want.empty()) return true;
      if(!i.contains(key) || !i[key].is_array()) return false;
      for(const auto &v : i[key])
        if(v.is_string() && want.count(up ? upper(v.get<std::string>()) : v.get<std::string>())) return true;
      return false;
    };
    if(!any_in("symbols", symbols, true) || !any_in("apis", apis, false)) continue;
    if(!kinds.empty()) {
      std::string k = i.contains("kind") && i["kind"].is_string() ? i["kind"].get<std::string>() : "";
      if(!kinds.count(k)) continue;
    }
    picked.push_back(s);
  }
  std::stable_sort(picked.begin(), picked.end(), [](const Seen *a, const Seen *b) { return a->time < b->time; });
  if(limit > 0 && static_cast<long long>(picked.size()) > limit) picked.erase(picked.begin(), picked.end() - limit);   // the newest
  for(const Seen *s : picked) out << s->line << "\n";
  out.flush();
  if(!out) return 1;
  if(!o.cursor.empty()) {
    cursor["files"] = next_files;   // days that left the store drop out of the cursor
    cursor["updated"] = iso_floor(now);
    std::string why;
    if(!atomic_write(o.cursor, cursor.dump(1) + "\n", &why)) {
      error = "cursor not written: " + why;
      return 1;
    }
  }
  return 0;
}

}  // namespace osa::news
