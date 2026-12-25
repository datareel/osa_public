// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_keys.h"

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <regex>
#include <set>

#include "feeds_registry.h"

extern char **environ;

namespace osa::news {

namespace {
bool var_name(const std::string &s) {
  static const std::regex re("^[A-Z][A-Z0-9_]{0,63}$");
  return std::regex_match(s, re);
}
bool simple(const std::string &s) {
  static const std::regex re("^[a-z0-9][a-z0-9_./-]{0,63}$");
  return std::regex_match(s, re);
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
}  // namespace

bool load_key_map(const J &j, KeyMap &out, std::vector<std::string> &errs) {
  out = KeyMap();
  if(!j.is_object() || j.value("schema", "") != "key_map/1") {
    errs.push_back("not a key_map/1 file");
    return false;
  }
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "schema" && it.key() != "description" && it.key() != "drsecrets" && it.key() != "records") errs.push_back("unknown key " + it.key());
  if(j.contains("drsecrets")) {
    if(!j["drsecrets"].is_string()) errs.push_back("drsecrets: not a path");
    else out.drsecrets = j["drsecrets"].get<std::string>();
  }
  if(!j.contains("records") || !j["records"].is_object()) {
    errs.push_back("records: missing");
    return false;
  }
  for(auto it = j["records"].begin(); it != j["records"].end(); ++it) {
    const J &r = it.value();
    if(!simple(it.key()) || !r.is_object() || !r.contains("group") || !r["group"].is_string() || !simple(r["group"].get<std::string>()) ||
       !r.contains("fields") || !r["fields"].is_object()) {
      errs.push_back("record " + it.key() + ": needs a group and fields");
      continue;
    }
    for(auto k = r.begin(); k != r.end(); ++k)
      if(k.key() != "group" && k.key() != "fields" && k.key() != "note" && k.key() != "feeds") errs.push_back("record " + it.key() + ": unknown key " + k.key());
    KeyMap::Rec rec;
    rec.group = r["group"].get<std::string>();
    if(r.contains("feeds")) {   // the feeds it serves (etc/feeds.json): market|news|broker/<provider>
      static const std::regex feed_re("^(market|news|broker)/[a-z][a-z0-9_]{0,31}$");
      if(!r["feeds"].is_array()) errs.push_back("record " + it.key() + ": feeds must be a list of stack/provider");
      else
        for(const J &f : r["feeds"]) {
          if(!f.is_string() || !std::regex_match(f.get<std::string>(), feed_re)) {
            errs.push_back("record " + it.key() + ": feeds: each market|news|broker/<provider>");
            continue;
          }
          rec.feeds.push_back(f.get<std::string>());
        }
    }
    for(auto f = r["fields"].begin(); f != r["fields"].end(); ++f) {
      if(!f.value().is_string() || !var_name(f.value().get<std::string>())) {
        errs.push_back("record " + it.key() + " field " + f.key() + ": not a variable name (the file holds names only)");
        continue;
      }
      rec.fields[f.key()] = f.value().get<std::string>();
    }
    out.records[it.key()] = rec;
  }
  return errs.empty();
}

bool load_key_map_file(const std::string &prod_data, const std::string &repo_dir, KeyMap &out, std::vector<std::string> &errs) {
  J j;
  std::string p = prod_data + "/etc/key_map.json";
  if(prod_data.empty() || !read_json(p, j)) {
    p = repo_dir + "/etc/key_map.json";
    if(!read_json(p, j)) {
      errs.push_back("no key map (" + p + ")");
      return false;
    }
  }
  return load_key_map(j, out, errs);
}

bool StoreKeys::load_group(const std::string &group) {
  if(groups_.count(group)) return true;
  if(failed_.count(group)) {
    why_ = failed_[group];
    return false;
  }
  std::vector<std::string> vars;
  for(auto &r : map_.records)
    if(r.second.group == group && record_in_use(r.first))   // a disabled feed's variables are not read
      for(auto &f : r.second.fields)
        if(std::find(vars.begin(), vars.end(), f.second) == vars.end()) vars.push_back(f.second);
  std::string script = !map_.drsecrets.empty() ? map_.drsecrets : env("OSA_DRSECRETS");
  auto fail = [&](const std::string &w) {
    failed_[group] = why_ = "key group " + group + ": " + w;
    return false;
  };
  if(script.empty()) return fail("no drsecrets script configured (key_map drsecrets or OSA_DRSECRETS)");
  if(access(script.c_str(), R_OK) != 0) return fail("no drsecrets script at " + script);
  // the child: source the group, then write NAME\0VALUE\0 for each mapped variable to the pipe (no shell text from
  // data: the script, group and names are arguments)
  std::vector<std::string> argv = {"/bin/bash", "-c",
                                   ". \"$1\" \"$2\" > /dev/null 2>&1 || exit 3; shift 2; for v in \"$@\"; do printf '%s\\0%s\\0' \"$v\" \"${!v}\"; done",
                                   "osa_keys", script, group};
  argv.insert(argv.end(), vars.begin(), vars.end());
  std::vector<char *> a;
  for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
  a.push_back(nullptr);
  int out[2];
  if(pipe2(out, O_CLOEXEC) != 0) return fail("pipe failed");
  posix_spawn_file_actions_t fa;
  posix_spawn_file_actions_init(&fa);
  posix_spawn_file_actions_adddup2(&fa, out[1], 1);
  posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_addopen(&fa, 2, "/dev/null", O_WRONLY, 0);
  pid_t pid = 0;
  int rc = posix_spawn(&pid, a[0], &fa, nullptr, a.data(), environ);
  posix_spawn_file_actions_destroy(&fa);
  close(out[1]);
  if(rc != 0) {
    close(out[0]);
    return fail("cannot start bash");
  }
  std::string got;
  char buf[4096];
  auto t0 = std::chrono::steady_clock::now();
  bool killed = false;
  for(;;) {
    struct pollfd pf = {out[0], POLLIN, 0};
    if(::poll(&pf, 1, 200) > 0) {
      ssize_t k = read(out[0], buf, sizeof buf);
      if(k <= 0) break;
      got.append(buf, static_cast<size_t>(k));
    }
    if(std::chrono::steady_clock::now() - t0 > std::chrono::seconds(30)) {
      ::kill(pid, SIGKILL);
      killed = true;
      break;
    }
  }
  close(out[0]);
  int st = 0;
  waitpid(pid, &st, 0);
  if(killed) return fail("drsecrets did not answer within 30 s");
  if(!WIFEXITED(st) || WEXITSTATUS(st) != 0)
    return fail("drsecrets did not load the group (exit " + std::to_string(WIFEXITED(st) ? WEXITSTATUS(st) : -1) + "; locked, or no database on this node)");
  std::map<std::string, std::string> vals;
  size_t p = 0;
  while(p < got.size()) {
    size_t a1 = got.find('\0', p);
    if(a1 == std::string::npos) break;
    size_t a2 = got.find('\0', a1 + 1);
    if(a2 == std::string::npos) break;
    std::string name = got.substr(p, a1 - p), value = got.substr(a1 + 1, a2 - a1 - 1);
    if(!value.empty()) vals[name] = value;
    p = a2 + 1;
  }
  std::fill(got.begin(), got.end(), '\0');
  groups_[group] = vals;
  return true;
}

bool StoreKeys::record_in_use(const std::string &record, std::string *why) const {
  auto r = map_.records.find(record);
  if(r == map_.records.end() || r->second.feeds.empty() || !feed_on_) return true;
  std::string off;
  for(const std::string &f : r->second.feeds) {
    std::string w;
    if(feed_on_(f, w)) return true;
    off += (off.empty() ? "" : "; ") + f + " " + w;
  }
  if(why) *why = off;
  return false;
}

bool StoreKeys::field(const std::string &record, const std::string &field, std::string &out) {
  auto r = map_.records.find(record);
  if(r == map_.records.end() || !r->second.fields.count(field)) {
    why_ = "no key " + record + " (" + field + ") in the key map";
    return false;
  }
  std::string off;
  if(!record_in_use(record, &off)) {   // the feed is no longer used: its key is not loaded
    why_ = "key " + record + " not loaded: its feed is disabled in etc/feeds.json (" + off + ")";
    return false;
  }
  const std::string &var = r->second.fields.at(field);
  std::string e = env(var.c_str());
  if(!e.empty()) {   // the job was started with the group loaded
    out = e;
    return true;
  }
  if(!load_group(r->second.group)) return false;
  auto v = groups_[r->second.group].find(var);
  if(v == groups_[r->second.group].end()) {
    why_ = "key " + record + " (" + field + "): group " + r->second.group + " has no value for it";
    return false;
  }
  out = v->second;
  return true;
}

LiveKeys::LiveKeys(const std::string &prod_data, const std::string &repo_dir) {
  KeyMap m;
  std::vector<std::string> errs;
  if(load_key_map_file(prod_data, repo_dir, m, errs)) {
    store_ = std::make_unique<StoreKeys>(std::move(m));
    std::string prod_root = prod_data, repo = repo_dir;
    store_->set_feed_on([prod_root, repo](const std::string &feed, std::string &why) {
      size_t s = feed.find('/');
      return data::feed_enabled(prod_root, feed.substr(0, s), feed.substr(s + 1), &why, repo);
    });
  } else {
    why_ = "key map refused:";
    for(auto &e : errs) why_ += " " + e + ";";
  }
}

bool LiveKeys::field(const std::string &record, const std::string &field, std::string &out) {
  return store_ && store_->field(record, field, out);
}

}  // namespace osa::news
