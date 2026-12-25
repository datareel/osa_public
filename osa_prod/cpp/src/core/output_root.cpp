// SPDX-License-Identifier: GPL-3.0-or-later
#include "output_root.h"

#include <filesystem>

#include "json_io.h"

namespace osa {

namespace fs = std::filesystem;

std::string staging_output_root(const std::string &prod_data) { return prod_data + "/staging/osa_data"; }

static std::string norm(const std::string &p) {
  std::error_code ec;
  fs::path w = fs::weakly_canonical(fs::path(p), ec);
  std::string s = (ec ? fs::path(p).lexically_normal() : w).string();
  while(s.size() > 1 && s.back() == '/') s.pop_back();
  return s;
}

static bool inside(const std::string &target, const std::string &root) {
  if(root.empty() || target.empty()) return false;
  std::string t = norm(target), r = norm(root);
  return t == r || (t.size() > r.size() && t.compare(0, r.size(), r) == 0 && t[r.size()] == '/');
}

OutputRoot read_output_root(const std::string &prod_data) {
  OutputRoot o;
  o.root = staging_output_root(prod_data);
  std::string p = prod_data + "/etc/output_root.json";
  if(prod_data.empty() || !fs::exists(p)) return o;
  J j;
  std::string why;
  if(!read_json(p, j, &why) || !j.is_object()) {
    o.error = "etc/output_root.json: " + (why.empty() ? "not a JSON object" : why) + " (writing staging)";
    return o;
  }
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "schema" && it.key() != "root" && it.key() != "since" && it.key() != "note") {
      o.error = "etc/output_root.json: unknown key " + it.key() + " (writing staging)";
      return o;
    }
  std::string root = j.value("root", "");
  if(j.value("schema", "") != "output_root/1" || root.empty() || root[0] != '/') {
    o.error = "etc/output_root.json: needs schema output_root/1 and an absolute root (writing staging)";
    return o;
  }
  if(!fs::is_directory(root)) {
    o.error = "etc/output_root.json: " + root + " is not a folder (writing staging)";
    return o;
  }
  o.root = root;
  o.handed_over = true;
  return o;
}

bool output_allowed(const std::string &prod_data, const std::string &target, const std::string &protected_root) {
  if(!inside(target, protected_root)) return true;
  OutputRoot o = read_output_root(prod_data);
  return o.handed_over && inside(target, o.root);
}

}  // namespace osa
