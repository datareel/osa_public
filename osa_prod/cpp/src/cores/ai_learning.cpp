// SPDX-License-Identifier: GPL-3.0-or-later
#include "ai_learning.h"

#include <algorithm>
#include <filesystem>
#include <vector>

#include <sys/stat.h>

#include "calendar.h"
#include "json_get.h"

namespace fs = std::filesystem;

namespace osa {

std::string learning_tables_dir(const std::string &prod_data) {
  const fs::path dir = fs::path(prod_data) / "learning";
  std::error_code ec;
  return !prod_data.empty() && fs::is_regular_file(dir / "brief.md", ec) ? dir.string() : "";
}

J learning_context(const std::string &prod_data) {
  const std::string dir = learning_tables_dir(prod_data);
  if(dir.empty()) return nullptr;
  std::vector<std::string> files;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec))
    if(e.path().extension() == ".csv") files.push_back(e.path().filename().string());
  std::sort(files.begin(), files.end());
  struct stat st;
  const bool known = ::stat((fs::path(dir) / "brief.md").c_str(), &st) == 0;
  return J{{"folder", dir}, {"start_with", "brief.md"}, {"files", files}, {"written", known ? J(cal::et_iso(static_cast<Ts>(st.st_mtime))) : J(nullptr)}};
}

J clean_suggestions(const J &list, int *left_out) {
  J out = J::array();
  int left = 0;
  if(list.is_array())
    for(const J &x : list) {
      const std::string setting = x.is_object() ? json_text(x, "setting") : "";
      if(setting.empty() || out.size() >= 20) {
        left++;
        continue;
      }
      const J value = x.contains("value") ? x["value"] : J(nullptr);
      out.push_back(J{{"setting", cut_text(setting, 100)}, {"value", value.dump().size() <= 500 ? value : J("too long to keep")},
                      {"why", cut_text(json_text(x, "why"), 1000)}});
    }
  if(left_out) *left_out = left;
  return out;
}

std::string suggestions_path(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "cores" / core / "suggestions.jsonl").string();
}

bool write_suggestions(const std::string &prod_data, const std::string &core, Ts t, const J &list, std::string *why) {
  const std::string file = suggestions_path(prod_data, core), time = cal::et_iso(t);
  std::error_code ec;
  if(fs::exists(file, ec))
    for(const J &r : read_jsonl(file))
      if(json_text(r, "time") >= time) return true;
  for(J x : clean_suggestions(list)) {
    x["schema"] = "suggestion/1";
    x["core"] = core;
    x["time"] = time;
    if(!append_jsonl(file, x, why)) return false;
  }
  return true;
}

}  // namespace osa
