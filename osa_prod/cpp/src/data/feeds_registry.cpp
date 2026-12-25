// SPDX-License-Identifier: GPL-3.0-or-later
#include "feeds_registry.h"

#include <sys/stat.h>
#include "repo_dir.h"

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <mutex>
#include <regex>
#include <set>

#include "calendar.h"
#include "provider_chain.h"

namespace fs = std::filesystem;

namespace osa::data {

const std::vector<std::string> &feed_stacks() {
  static const std::vector<std::string> s = {"market", "news", "broker"};
  return s;
}

std::string feed_stack_of(const std::string &s) {
  if(s == "news" || s.rfind("news_", 0) == 0) return "news";
  return "market";
}

J FeedEntry::to_json() const {
  return J{{"stack", stack}, {"name", name}, {"enabled", enabled}, {"reason", reason}, {"changed", changed}};
}

// ---------------- the loader ----------------

namespace {
bool good_name(const std::string &n) {
  static const std::regex re("^[a-z][a-z0-9_]{0,31}$");
  return std::regex_match(n, re);
}
bool has_host(const std::string &v) {
  static const std::regex host(R"((://)|(\b[a-z0-9-]+\.(com|net|io|org|markets|app|co|us)\b))", std::regex::icase);
  return std::regex_search(v, host);
}
bool credential_key(const std::string &k) {
  std::string l = k;
  std::transform(l.begin(), l.end(), l.begin(), ::tolower);
  for(const char *w : {"key", "secret", "token", "password", "passwd", "auth"})
    if(l.find(w) != std::string::npos) return true;
  return false;
}
bool printable(const std::string &s) {
  for(unsigned char c : s)
    if(c < 0x20 || c == 0x7f) return false;
  return true;
}
}  // namespace

bool load_feeds(const J &file, std::vector<FeedEntry> &out, std::vector<std::string> &errs, const std::vector<FeedEntry> *catalog) {
  size_t errs0 = errs.size();
  std::vector<FeedEntry> got;
  if(!file.is_object()) {
    errs.push_back("feeds: not a JSON object");
    return false;
  }
  for(auto it = file.begin(); it != file.end(); ++it)
    if(it.key() != "schema" && it.key() != "description" && it.key() != "feeds")
      errs.push_back("feeds." + it.key() + (credential_key(it.key()) ? ": credential keys are refused (keys live in the key store)" : ": unknown key"));
  if(file.value("schema", "") != "feeds/1") errs.push_back("feeds.schema: must be \"feeds/1\"");
  if(file.contains("description") && !file["description"].is_string()) errs.push_back("feeds.description: must be text");
  if(!file.contains("feeds") || !file["feeds"].is_array()) {
    errs.push_back("feeds.feeds: missing (a list of {stack, name, enabled, reason, changed})");
    return false;
  }
  std::set<std::string> seen, cat;
  if(catalog)
    for(const FeedEntry &e : *catalog) cat.insert(e.id());
  int i = 0;
  for(const J &f : file["feeds"]) {
    std::string w = "feeds[" + std::to_string(i++) + "]";
    if(!f.is_object()) {
      errs.push_back(w + ": must be an object");
      continue;
    }
    bool bad = false;
    for(auto it = f.begin(); it != f.end(); ++it)
      if(it.key() != "stack" && it.key() != "name" && it.key() != "enabled" && it.key() != "reason" && it.key() != "changed") {
        errs.push_back(w + "." + it.key() + (credential_key(it.key()) ? ": credential keys are refused (keys live in the key store)" : ": unknown key"));
        bad = true;
      }
    FeedEntry e;
    if(!f.contains("stack") || !f["stack"].is_string() ||
       std::find(feed_stacks().begin(), feed_stacks().end(), f["stack"].get<std::string>()) == feed_stacks().end()) {
      errs.push_back(w + ".stack: required, market, news or broker");
      continue;
    }
    e.stack = f["stack"].get<std::string>();
    if(!f.contains("name") || !f["name"].is_string() || !good_name(f["name"].get<std::string>())) {
      errs.push_back(w + ".name: required, [a-z][a-z0-9_]* (a provider name, never a host)");
      continue;
    }
    e.name = f["name"].get<std::string>();
    w = "feeds[" + e.id() + "]";
    if(!f.contains("enabled") || !f["enabled"].is_boolean()) {
      errs.push_back(w + ".enabled: required, true or false");
      bad = true;
    } else e.enabled = f["enabled"].get<bool>();
    if(f.contains("reason")) {
      if(!f["reason"].is_string()) {
        errs.push_back(w + ".reason: must be text");
        bad = true;
      } else {
        e.reason = f["reason"].get<std::string>();
        if(e.reason.size() > 200 || !printable(e.reason)) {
          errs.push_back(w + ".reason: one line of at most 200 characters");
          bad = true;
        } else if(has_host(e.reason)) {
          errs.push_back(w + ".reason: names a host (provider names only, no host names in config)");
          bad = true;
        }
      }
    }
    if(!e.enabled && e.reason.find_first_not_of(" \t") == std::string::npos) {
      errs.push_back(w + ".reason: required when disabled (why the feed is no longer used)");
      bad = true;
    }
    cal::Date d;
    if(!f.contains("changed") || !f["changed"].is_string() || !cal::parse_date(f["changed"].get<std::string>(), d) ||
       cal::iso(d) != f["changed"].get<std::string>()) {
      errs.push_back(w + ".changed: required, a date YYYY-MM-DD");
      bad = true;
    } else e.changed = f["changed"].get<std::string>();
    if(!seen.insert(e.id()).second) {
      errs.push_back(w + ": listed twice");
      bad = true;
    }
    if(catalog && !cat.count(e.id())) {
      errs.push_back(w + ": unknown provider (not in the repo's etc/feeds.json catalog)");
      bad = true;
    }
    if(!bad) got.push_back(e);
  }
  if(errs.size() != errs0) return false;
  out = got;
  return true;
}

// ---------------- the registry ----------------

FeedsRegistry::FeedsRegistry(std::string prod_data, std::string repo_dir) : prod_data_(std::move(prod_data)), repo_(std::move(repo_dir)) {}

std::string FeedsRegistry::data_path() const { return prod_data_.empty() ? "" : prod_data_ + "/etc/feeds.json"; }
std::string FeedsRegistry::repo_path() const { return repo_ + "/etc/feeds.json"; }

FeedsRegistry::Mark FeedsRegistry::mark_of(const std::string &path) {
  Mark m;
  struct stat st;
  if(path.empty() || ::stat(path.c_str(), &st) != 0) return m;
  m.exists = true;
  m.mtime_ns = static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
  m.size = static_cast<long long>(st.st_size);
  m.ino = static_cast<long long>(st.st_ino);
  return m;
}

bool FeedsRegistry::refresh() {
  Mark rm = mark_of(repo_path()), dm = mark_of(data_path());
  bool repo_changed = first_ || !(rm == repo_mark_), data_changed = first_ || !(dm == data_mark_) || repo_changed;
  if(!repo_changed && !data_changed) return false;
  first_ = false;
  if(repo_changed) {
    repo_mark_ = rm;
    J j;
    std::string why;
    std::vector<FeedEntry> c;
    std::vector<std::string> errs;
    if(!read_json(repo_path(), j, &why)) {
      repo_error_ = repo_path() + ": " + (why.empty() ? "not readable" : why) + " (no catalog: every provider counts as enabled)";
      cat_.clear();
    } else if(!load_feeds(j, c, errs)) {
      repo_error_ = repo_path() + " refused: " + errs.front();
      cat_.clear();
    } else {
      repo_error_.clear();
      cat_ = c;
    }
  }
  if(data_changed) {
    data_mark_ = dm;
    if(!dm.exists) {
      data_.clear();
      data_error_.clear();
    } else {
      J j;
      std::string why;
      std::vector<FeedEntry> d;
      std::vector<std::string> errs;
      if(!read_json(data_path(), j, &why)) data_error_ = data_path() + ": " + (why.empty() ? "not readable" : why) + " (the last good registry is kept)";
      else if(!load_feeds(j, d, errs, &cat_)) {
        data_error_ = data_path() + " refused: " + errs.front() + (errs.size() > 1 ? " (+" + std::to_string(errs.size() - 1) + " more)" : "") +
                      " (the last good registry is kept)";
      } else {
        data_error_.clear();
        data_ = d;   // the last good copy (kept when a later one is refused)
      }
    }
  }
  loads_++;
  rebuild();
  return true;
}

void FeedsRegistry::rebuild() {
  std::map<std::string, const FeedEntry *> over;
  for(const FeedEntry &e : data_) over[e.id()] = &e;
  eff_.clear();
  for(const FeedEntry &c : cat_) {
    auto it = over.find(c.id());
    eff_.push_back(it != over.end() ? *it->second : c);
  }
  error_ = repo_error_;
  if(!data_error_.empty()) error_ += (error_.empty() ? "" : "; ") + data_error_;
}

const FeedEntry *FeedsRegistry::find(const std::string &stack, const std::string &name) const {
  for(const FeedEntry &e : eff_)
    if(e.stack == stack && e.name == name) return &e;
  return nullptr;
}

bool FeedsRegistry::enabled(const std::string &stack, const std::string &name, std::string *why) const {
  const FeedEntry *e = find(stack, name);
  if(!e || e->enabled) return true;
  if(why) *why = e->reason + " (since " + e->changed + ")";
  return false;
}

namespace {
std::string default_repo() { return osa::repo_dir(); }   // A212: env, the program's checkout, the build path
std::mutex g_mu;
std::map<std::string, FeedsRegistry> &cache() {
  static std::map<std::string, FeedsRegistry> c;
  return c;
}
}  // namespace

FeedsRegistry feeds_now(const std::string &prod_data, const std::string &repo_dir) {
  std::string repo = repo_dir.empty() ? default_repo() : repo_dir;
  std::lock_guard<std::mutex> lk(g_mu);
  auto key = prod_data + "\n" + repo;
  auto it = cache().find(key);
  if(it == cache().end()) it = cache().emplace(key, FeedsRegistry(prod_data, repo)).first;
  it->second.refresh();
  return it->second;
}

bool feed_enabled(const std::string &prod_data, const std::string &stack, const std::string &name, std::string *why, const std::string &repo_dir) {
  return feeds_now(prod_data, repo_dir).enabled(stack, name, why);
}

bool probe_skip(const std::string &prod_data, const std::string &service, const std::string &provider, std::string &why) {
  std::string r;
  if(feed_enabled(prod_data, feed_stack_of(service), provider, &r)) return false;
  why = "disabled: " + r;
  return true;
}

std::string PaidGap::text() const {
  std::string p;
  for(const auto &n : paid) p += (p.empty() ? "" : ", ") + n;
  if(stack == "broker") return "every broker account is disabled (" + p + ")";
  return chain + ": every paid provider is disabled (" + p + ")" +
         (free_left ? ", the chain runs on free providers only" : ", and every free one: the data type is not fetched");
}

std::vector<PaidGap> paid_gaps(const ProvidersConfig &pc, const FeedsRegistry &reg) {
  std::vector<PaidGap> out;
  for(const auto &kv : pc.services) {
    const ChainConfig &c = kv.second;
    std::string stack = feed_stack_of(kv.first);
    PaidGap g;
    g.stack = stack;
    g.chain = kv.first;
    bool paid_on = false;
    for(const auto &p : c.chain) {
      bool on = reg.enabled(stack, p.name);
      if(p.paid) {
        g.paid.push_back(p.name);
        paid_on = paid_on || on;
      } else g.free_left = g.free_left || on;
    }
    if(!g.paid.empty() && !paid_on) out.push_back(g);
  }
  PaidGap b;
  b.stack = b.chain = "broker";
  bool any_on = false;
  for(const FeedEntry &e : reg.entries())
    if(e.stack == "broker") {
      b.paid.push_back(e.name);
      any_on = any_on || e.enabled;
    }
  if(!b.paid.empty() && !any_on) out.push_back(b);
  return out;
}

// ---------------- the edit ----------------

bool resolve_feed(const FeedsRegistry &reg, const std::string &name, FeedEntry &out, std::string &why) {
  size_t slash = name.find('/');
  std::vector<const FeedEntry *> hits;
  for(const FeedEntry &e : reg.entries())
    if(slash == std::string::npos ? e.name == name : e.id() == name) hits.push_back(&e);
  if(hits.empty()) {
    why = "unknown provider " + name + " (not in etc/feeds.json; `osa feeds list` shows them)";
    return false;
  }
  if(hits.size() > 1) {
    why = name + " is in more than one stack: say";
    for(auto *h : hits) why += " " + h->id();
    return false;
  }
  out = *hits.front();
  return true;
}

bool set_feed(const std::string &prod_data, const std::string &repo_dir, const std::string &name, bool enable, const std::string &reason,
              const std::string &day, FeedChange &out, std::string &why) {
  out = FeedChange();
  if(prod_data.empty()) {
    why = "$OSA_PROD_DATA is not set";
    return false;
  }
  std::string r = reason;
  if(!enable && r.find_first_not_of(" \t") == std::string::npos) {
    why = "disable needs --reason TEXT (why the feed is no longer used)";
    return false;
  }
  std::error_code ec;
  fs::create_directories(prod_data + "/etc", ec);
  bool ok = false;
  std::string lock_why;
  // one writer at a time (read, change, write under the lock)
  bool locked = with_lock(prod_data + "/etc/feeds.json", [&] {
    FeedsRegistry reg(prod_data, repo_dir.empty() ? default_repo() : repo_dir);
    reg.refresh();
    if(reg.catalog().empty()) {
      why = "no catalog: " + reg.error();
      return;
    }
    if(!reg.error().empty() && reg.error().find(reg.data_path()) != std::string::npos) {
      why = "the data root's etc/feeds.json is refused, fix it first: " + reg.error();
      return;
    }
    FeedEntry e;
    if(!resolve_feed(reg, name, e, why)) return;
    out.before = e;
    out.path = reg.data_path();
    if(e.enabled == enable && (enable || e.reason == r)) {
      out.after = e;
      ok = true;   // already so: nothing written
      return;
    }
    e.enabled = enable;
    e.reason = enable ? "" : r;
    e.changed = day;
    std::vector<FeedEntry> all = reg.entries();
    for(FeedEntry &x : all)
      if(x.id() == e.id()) x = e;
    J list = J::array();
    for(const FeedEntry &x : all) list.push_back(x.to_json());
    J file = {{"schema", "feeds/1"},
              {"description", "The feeds registry of this data root (docs/data_providers.md \"The feeds registry\"): written by "
                              "`osa feeds enable|disable`, every change in the audit trail. It wins over the repo's etc/feeds.json."},
              {"feeds", list}};
    // the new file must load against the catalog before it replaces the old one
    std::vector<FeedEntry> chk;
    std::vector<std::string> errs;
    if(!load_feeds(file, chk, errs, &reg.catalog())) {
      why = "refused: " + errs.front();
      return;
    }
    std::string w;
    if(!atomic_write(out.path, file.dump(1) + "\n", &w)) {
      why = "cannot write " + out.path + ": " + w;
      return;
    }
    out.after = e;
    out.changed = true;
    ok = true;
  }, &lock_why);
  if(!locked && why.empty()) why = "cannot lock etc/feeds.json: " + lock_why;
  return locked && ok;
}

}  // namespace osa::data
