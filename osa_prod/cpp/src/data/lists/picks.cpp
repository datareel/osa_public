// SPDX-License-Identifier: GPL-3.0-or-later
// picks.cpp: the hot picks requests and their fold (picks.h).
#include "picks.h"

#include <fcntl.h>
#include <pwd.h>
#include <unistd.h>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <random>
#include <regex>
#include <sstream>
#include <tuple>

#include "calendar.h"
#include "json_io.h"

namespace osa::lists::picks {

namespace {

const char *const SESSIONS[] = {"pre", "regular", "post"};

long long floor_div(long long a, long long b) { return a >= 0 ? a / b : -((-a + b - 1) / b); }

std::string lower(std::string s) {
  for(auto &c : s) c = (char)std::tolower((unsigned char)c);
  return s;
}

std::string py_repr_str(const std::string &s) {   // repr(str) for the error texts: '...'
  return s.find('\'') != std::string::npos && s.find('"') == std::string::npos ? "\"" + s + "\"" : "'" + s + "'";
}

const std::regex &SOURCE_RE() {
  static const std::regex r(R"(^(manual|finviz):[A-Za-z0-9_.@-]{1,40}$)");
  return r;
}
const std::regex &TICKER_RE() {
  static const std::regex r(R"(^[A-Z][A-Z0-9.\-]{0,9}$)");
  return r;
}

// the first n code points of UTF-8 text
std::string head_chars(const std::string &s, size_t n) {
  size_t i = 0, k = 0;
  while(i < s.size() && k < n) {
    unsigned char c = (unsigned char)s[i];
    i += c < 0x80 ? 1 : c < 0xE0 ? 2 : c < 0xF0 ? 3 : 4;
    k++;
  }
  return s.substr(0, std::min(i, s.size()));
}
size_t char_len(const std::string &s) {
  size_t k = 0;
  for(unsigned char c : s) k += (c & 0xC0) != 0x80;
  return k;
}

std::string s_of(const OJ &p, const char *k) {   // str(p.get(k)) for a text field, "" when missing or null
  auto it = p.find(k);
  if(it == p.end() || it->is_null()) return "";
  return it->is_string() ? it->get<std::string>() : it->dump();
}

long long priority_of(const OJ &p) {   // (p.get("priority") or 0)
  auto it = p.find("priority");
  if(it == p.end() || !it->is_number()) return 0;
  return it->is_number_integer() ? it->get<long long>() : (long long)it->get<double>();
}

bool order_less(const OJ &a, const OJ &b) {
  int ma = is_manual(s_of(a, "source")) ? 0 : 1, mb = is_manual(s_of(b, "source")) ? 0 : 1;
  if(ma != mb) return ma < mb;
  long long pa = priority_of(a), pb = priority_of(b);
  if(pa != pb) return pa > pb;
  std::string ca = s_of(a, "created"), cb = s_of(b, "created");
  if(ca != cb) return ca < cb;
  return s_of(a, "ticker") < s_of(b, "ticker");
}

std::string random_hex6() {
  std::random_device rd;
  char b[8];
  std::snprintf(b, sizeof b, "%06x", unsigned(rd()) & 0xffffffu);
  return b;
}

double round4(double v) {   // round(v, 4)
  char b[64];
  std::snprintf(b, sizeof b, "%.4f", v);
  return std::strtod(b, nullptr);
}

}  // namespace

Naive naive_of(Ts utc) {
  cal::EtTime e = cal::to_et(utc);
  return (Naive)cal::days_from_civil(e.date) * 86400 + e.minute * 60 + e.second;
}

std::string iso(Naive n) {
  long long d = floor_div(n, 86400), s = n - d * 86400;
  cal::Date day = cal::civil_from_days((long)d);
  char b[32];
  std::snprintf(b, sizeof b, "%sT%02d:%02d:%02d", cal::iso(day).c_str(), int(s / 3600), int(s / 60 % 60), int(s % 60));
  return b;
}

std::optional<Naive> parse_naive(const std::string &text) {
  IsoTime t;
  if(!parse_iso_time(text, t)) return std::nullopt;
  if(t.aware) return naive_of((Ts)(t.wall - t.offset));
  return (Naive)t.wall;
}

Naive session_end(Naive now, const std::string &which) {
  long long day = floor_div(now, 86400);
  for(int guard = 0; guard < 30; guard++, day++) {
    cal::Date d = cal::civil_from_days((long)day);
    if(!cal::is_trading_day(d)) continue;
    int minute = which == "pre" ? 9 * 60 + 30
                 : which == "regular" ? cal::session_end_minute(d, cal::Session::Regular)
                                      : cal::session_end_minute(d, cal::Session::Post);
    Naive end = day * 86400 + minute * 60LL;
    if(end > now) return end;
  }
  return now + 86400;   // not reached: a trading day comes within 30 days
}

Naive resolve_expires(const std::string &expires, Naive now) {
  std::string text = py_strip(expires.empty() ? std::string("day") : expires), l = lower(text);
  if(l == "pre" || l == "regular" || l == "post" || l == "day") return session_end(now, l);
  auto t = parse_naive(text);
  if(!t) throw PickError("expires " + py_repr_str(text) + ": an ISO time (2026-11-05T15:30) or pre / regular / post / day");
  if(*t <= now) throw PickError("expires " + text + ": already past (" + iso(now) + ")");
  return *t;
}

bool is_manual(const std::string &source) { return source.rfind("manual:", 0) == 0; }

std::string normalize_ticker(const std::string &ticker) {
  std::string t = ascii_upper(py_strip(ticker));
  if(!std::regex_match(t, TICKER_RE())) throw PickError("ticker " + py_repr_str(ticker) + " is not a ticker");
  return t;
}

std::string manual_source(const std::string &user_in) {
  std::string user = user_in;
  if(user.empty()) {
    const char *e = std::getenv("OSA_PICKS_USER");
    if(e) user = e;
  }
  if(user.empty()) {
    struct passwd *pw = getpwuid(getuid());
    if(pw && pw->pw_name) user = pw->pw_name;
  }
  std::string u;
  for(unsigned char c : user)
    if(std::isalnum(c) || c == '_' || c == '.' || c == '@' || c == '-') u += (char)c;
  u = u.substr(0, 40);
  return "manual:" + (u.empty() ? std::string("user") : u);
}

OJ make_request(const RequestArgs &a, Naive now) {
  if(a.action != "add" && a.action != "remove") throw PickError("action " + py_repr_str(a.action) + ": add or remove");
  std::string source = a.source.empty() ? manual_source("") : a.source;
  if(!std::regex_match(source, SOURCE_RE())) throw PickError("source " + py_repr_str(source) + ": manual:<user> or finviz:<screen>");
  std::string ticker = (!a.ticker.empty() || a.action == "add") ? normalize_ticker(a.ticker) : "";
  std::string side = lower(py_strip(a.side.empty() ? std::string("long") : a.side));
  if(side != "long" && side != "short") throw PickError("side " + py_repr_str(side) + ": long or short");
  double sf = a.size_factor;
  if(!(SIZE_MIN <= sf && sf <= SIZE_HARD_MAX))
    throw PickError("size factor " + py_float(sf) + ": 0.1-1 (above 1 up to 3.0, and the trader caps it at its pick_size_factor_max)");
  std::vector<std::string> names;
  {
    static const std::regex SPLIT(R"([,\s]+)");
    std::sregex_token_iterator it(a.sessions.begin(), a.sessions.end(), SPLIT, -1), end;
    for(; it != end; ++it)
      if(!it->str().empty()) names.push_back(lower(py_strip(it->str())));
  }
  if(names.empty()) names = {"pre", "regular", "post"};
  std::string bad;
  for(auto &x : names)
    if(x != "pre" && x != "regular" && x != "post") bad += (bad.empty() ? "" : ", ") + x;
  if(!bad.empty()) throw PickError("sessions " + bad + ": pre, regular, post");
  OJ sessions = OJ::array();
  for(const char *s : SESSIONS)
    if(std::find(names.begin(), names.end(), s) != names.end()) sessions.push_back(s);
  long long pr = a.priority ? *a.priority : is_manual(source) ? MANUAL_PRIORITY : FEED_PRIORITY;
  if(pr < 0 || pr > 9) throw PickError("priority " + std::to_string(pr) + ": 0-9");
  std::string reason;
  {
    std::istringstream in(a.reason);
    std::string w;
    while(in >> w) reason += (reason.empty() ? "" : " ") + w;
    reason = head_chars(reason, REASON_MAX);
  }
  Naive expires_at = resolve_expires(a.expires, now);
  std::string created = iso(now);
  std::string stamp = created.substr(0, 4) + created.substr(5, 2) + created.substr(8, 2) + created.substr(11, 2) +
                      created.substr(14, 2) + created.substr(17, 2);
  OJ r = OJ::object();
  r["id"] = stamp + "-" + (ticker.empty() ? std::string("X") : ticker) + "-" + (a.id_suffix.empty() ? random_hex6() : a.id_suffix);
  r["ticker"] = ticker;
  r["side"] = side;
  r["reason"] = reason;
  r["source"] = source;
  r["created"] = created;
  r["expires"] = a.expires.empty() ? std::string("day") : a.expires;
  r["expires_at"] = iso(expires_at);
  r["size_factor"] = round4(sf);
  r["sessions"] = sessions;
  r["priority"] = pr;
  r["action"] = a.action;
  if(!a.target_id.empty()) r["target_id"] = a.target_id;
  return r;
}

bool valid_line(const OJ &r) {
  if(!r.is_object()) return false;
  std::string a = s_of(r, "action");
  if(a != "add" && a != "remove") return false;
  auto src = r.find("source");
  if(src == r.end() || !src->is_string() || !std::regex_match(src->get<std::string>(), SOURCE_RE())) return false;
  auto c = r.find("created"), e = r.find("expires_at");
  if(c == r.end() || !c->is_string() || e == r.end() || !e->is_string()) return false;
  if(a == "remove") return true;
  auto t = r.find("ticker");
  return t != r.end() && t->is_string() && std::regex_match(t->get<std::string>(), TICKER_RE());
}

std::vector<OJ> parse_requests(const std::string &text, const std::string &label, std::vector<std::string> *warnings) {
  std::vector<OJ> out;
  std::istringstream in(text);
  std::string line;
  int n = 0;
  while(std::getline(in, line)) {
    n++;
    if(py_strip(line).empty()) continue;
    OJ r = OJ::parse(line, nullptr, false);
    if(r.is_discarded()) {
      if(warnings) warnings->push_back(label + " line " + std::to_string(n) + ": not JSON, skipped");
      continue;
    }
    if(valid_line(r)) out.push_back(std::move(r));
    else if(warnings) warnings->push_back(label + " line " + std::to_string(n) + ": not a pick request, skipped");
  }
  return out;
}

Fold fold_state(const std::vector<OJ> &requests, Naive now) {
  std::vector<std::pair<std::string, OJ>> entries;   // id -> request, in insertion order
  std::map<std::string, std::pair<std::string, std::string>> blocks;
  std::vector<std::string> block_order;
  for(auto &r : requests) {
    std::string t = s_of(r, "ticker");
    if(s_of(r, "action") == "add") {
      auto b = blocks.find(t);
      std::string created = s_of(r, "created");
      if(!is_manual(s_of(r, "source")) && b != blocks.end() && b->second.first <= created && created < b->second.second) continue;
      std::string id = s_of(r, "id");
      auto it = std::find_if(entries.begin(), entries.end(), [&](const auto &e) { return e.first == id; });
      if(it != entries.end()) it->second = r;
      else entries.push_back({id, r});
      continue;
    }
    bool manual = is_manual(s_of(r, "source"));
    std::string target = s_of(r, "target_id");
    std::vector<std::pair<std::string, OJ>> keep;
    for(auto &e : entries) {
      bool match = (!target.empty() && e.first == target) || (target.empty() && !t.empty() && s_of(e.second, "ticker") == t);
      if(match && (manual || s_of(e.second, "source") == s_of(r, "source"))) {
        if(!target.empty()) t = s_of(e.second, "ticker");
        continue;
      }
      keep.push_back(e);
    }
    entries = std::move(keep);
    if(manual && !t.empty()) {
      if(!blocks.count(t)) block_order.push_back(t);
      blocks[t] = {s_of(r, "created"), s_of(r, "expires_at")};
    }
  }
  std::vector<std::string> best_order;
  std::map<std::string, OJ> best;
  auto rank = [](const OJ &p) { return std::make_tuple(is_manual(s_of(p, "source")) ? 1 : 0, s_of(p, "created"), s_of(p, "id")); };
  for(auto &kv : entries) {
    const OJ &e = kv.second;
    auto ex = parse_naive(s_of(e, "expires_at"));
    if(!ex || *ex <= now) continue;
    std::string tk = s_of(e, "ticker");
    auto it = best.find(tk);
    if(it == best.end()) {
      best[tk] = e;
      best_order.push_back(tk);
    } else if(rank(e) > rank(it->second)) it->second = e;
  }
  Fold f;
  for(auto &t : best_order) f.picks.push_back(best[t]);
  std::stable_sort(f.picks.begin(), f.picks.end(), order_less);
  f.blocked = OJ::object();
  std::string n = iso(now);
  for(auto &t : block_order) {
    auto &b = blocks[t];
    if(b.first <= n && n < b.second) f.blocked[t] = b.second;
  }
  return f;
}

OJ active_doc(const std::vector<OJ> &requests, Naive now) {
  Fold st = fold_state(requests, now);
  long long manual = 0;
  for(auto &p : st.picks) manual += is_manual(s_of(p, "source"));
  OJ doc = OJ::object();
  doc["generated"] = iso(now);
  doc["picks"] = OJ::array();
  for(auto &p : st.picks) doc["picks"].push_back(p);
  doc["blocked"] = st.blocked;
  OJ counts = OJ::object();
  counts["active"] = (long long)st.picks.size();
  counts["manual"] = manual;
  counts["feed"] = (long long)st.picks.size() - manual;
  counts["requests"] = (long long)requests.size();
  doc["counts"] = counts;
  return doc;
}

std::string active_text(const OJ &doc) { return py_dumps_ordered(doc, 1) + "\n"; }
std::string request_line(const OJ &r) { return py_dumps_ordered(r, -1) + "\n"; }

std::string requests_path(const std::string &folder) { return folder + "/requests.jsonl"; }
std::string active_path(const std::string &folder) { return folder + "/active.json"; }

std::vector<OJ> read_requests(const std::string &folder, std::vector<std::string> *warnings) {
  std::string text;
  if(!read_text(requests_path(folder), text)) return {};
  return parse_requests(text, requests_path(folder), warnings);
}

OJ write_active(const std::string &folder, Naive now) {
  OJ doc = active_doc(read_requests(folder, nullptr), now);
  std::string why;
  if(!atomic_write(active_path(folder), active_text(doc), &why)) throw std::runtime_error("cannot write " + active_path(folder) + ": " + why);
  return doc;
}

OJ read_active(const std::string &folder) {
  std::string text;
  if(!read_text(active_path(folder), text)) return OJ::object();
  OJ doc = OJ::parse(text, nullptr, false);
  return doc.is_object() ? doc : OJ::object();
}

OJ append(const std::string &folder, const std::vector<OJ> &requests, Naive now) {
  if(requests.empty()) return read_active(folder);
  std::string text;
  for(auto &r : requests) text += request_line(r);
  OJ doc;
  std::string err, why;
  bool locked = with_lock(requests_path(folder), [&]() {
    std::string path = requests_path(folder);
    int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
    if(fd < 0) { err = "cannot open " + path + ": " + std::strerror(errno); return; }
    bool ok = ::write(fd, text.data(), text.size()) == (ssize_t)text.size() && ::fsync(fd) == 0;
    ::close(fd);
    if(!ok) { err = "cannot write " + path; return; }
    try {
      doc = write_active(folder, now);
    } catch(const std::exception &e) {
      err = e.what();
    }
  }, &why);
  if(!locked) throw std::runtime_error("cannot lock " + requests_path(folder) + ": " + why);
  if(!err.empty()) throw std::runtime_error(err);
  return doc;
}

std::string list_line(const OJ &p) {
  std::string sf;
  auto f = p.find("size_factor");
  double v = f != p.end() && f->is_number() ? f->get<double>() : 1.0;
  if(v == 0) v = 1.0;
  if(v != 1) sf = " size x" + fmt("%g", v);
  std::vector<std::string> ses;
  auto s = p.find("sessions");
  if(s != p.end() && s->is_array())
    for(auto &x : *s) ses.push_back(x.is_string() ? x.get<std::string>() : x.dump());
  if(ses.empty()) ses = {"pre", "regular", "post"};
  std::string sess;
  if(ses != std::vector<std::string>{"pre", "regular", "post"}) {
    sess = " [";
    for(size_t i = 0; i < ses.size(); i++) sess += (i ? "," : "") + ses[i];
    sess += "]";
  }
  std::string side = s_of(p, "side") == "long" ? "" : " " + s_of(p, "side") + " (recorded, not traded)";
  std::string ea = s_of(p, "expires_at");
  std::string until = ea.size() >= 16 ? ea.substr(5, 11) : ea.substr(std::min<size_t>(5, ea.size()));
  for(auto &c : until)
    if(c == 'T') c = ' ';
  auto pad = [](std::string x, size_t w) {
    while(char_len(x) < w) x += ' ';
    return x;
  };
  return "  " + pad(s_of(p, "ticker"), 6) + " " + pad(s_of(p, "source"), 22) + " until " + until + sess + " p" + s_of(p, "priority") +
         sf + side + "  " + s_of(p, "reason") + "  (" + s_of(p, "id") + ")";
}

OJ hot_pick(const std::string &sym, const std::string &reason, const std::string &user, Naive now, const std::string &id_suffix) {
  RequestArgs a;
  a.ticker = sym;
  a.action = "add";
  a.reason = head_chars(reason, HOT_REASON_MAX);
  a.source = manual_source(user);
  a.expires = "day";
  a.priority = HOT_PICK_PRIORITY;
  a.id_suffix = id_suffix;
  return make_request(a, now);
}

size_t adds_since(const std::vector<OJ> &requests, const std::string &source, Naive now, long long seconds) {
  size_t n = 0;
  for(auto &r : requests) {
    if(s_of(r, "action") != "add" || s_of(r, "source") != source) continue;
    auto c = parse_naive(s_of(r, "created"));
    if(c && *c <= now && now - *c <= seconds) n++;
  }
  return n;
}

}  // namespace osa::lists::picks
