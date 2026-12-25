// SPDX-License-Identifier: GPL-3.0-or-later
#include "core_admin.h"

#include <ctime>
#include <filesystem>
#include <iostream>
#include <algorithm>
#include <cstdlib>
#include <map>
#include <regex>
#include <vector>

#include "gui_model.h"
#include "json_io.h"
#include "repo_dir.h"
#include "calendar.h"

namespace osa::admin {
namespace fs = std::filesystem;
using namespace osagui;

namespace {
bool good_name(const std::string &n) {
  static const std::regex rx("^[a-z][a-z0-9_]{1,39}$");
  return std::regex_match(n, rx);
}
// every changed leaf, "settings.max_shares: 10 -> 20"
void diff(const J &a, const J &b, const std::string &at, std::vector<std::string> &out) {
  if(a.is_object() && b.is_object()) {
    for(auto it = b.begin(); it != b.end(); ++it) diff(a.contains(it.key()) ? a[it.key()] : J(), it.value(), at.empty() ? it.key() : at + "." + it.key(), out);
    return;
  }
  if(a != b) out.push_back(at + ": " + (a.is_null() ? "(default)" : a.dump()) + " -> " + b.dump());
}
std::string preset_path(const std::string &data, const std::string &p) { return data + "/etc/core_presets/" + p + ".json"; }
int refuse(std::ostream &out, const std::string &why) {
  out << "refused: " << why << "\n";
  return 1;
}
}  // namespace

int create(const CreateOptions &o, std::ostream &out) {
  if(!good_name(o.name)) return refuse(out, "a core's name is 2 to 40 of a-z 0-9 _, a letter first");
  const std::string dir = o.data + "/cores/" + o.name;
  if(fs::exists(dir)) return refuse(out, dir + " is there already");
  if(!fs::is_directory(o.data + "/cores")) return refuse(out, "no " + o.data + "/cores");
  std::string src;
  for(const std::string &p : {o.data + "/cores/" + o.from + "/core.json", o.repo + "/cores/" + o.from + "/core.json"})
    if(src.empty() && good_name(o.from) && fs::exists(p)) src = p;
  J j;
  std::string why;
  if(src.empty()) return refuse(out, "no core " + o.from + " to start from");
  if(!read_json(src, j, &why) || !j.is_object()) return refuse(out, src + ": " + why);
  j["name"] = o.name;
  j["description"] = o.description.empty() ? "Started from " + o.from + " on " + cal::iso(cal::to_et(o.now).date) + "." : o.description;
  j["enabled"] = false;
  j["run_mode"] = "virtual";
  j.erase("broker");
  const std::string text = j.dump(2) + "\n";
  CheckResult c = check_core_text(o.name, text);
  if(!c.ok) return refuse(out, join(c.errors, "; "));
  // the folder appears with its file in it: the manager must never see a core without one
  const std::string tmp = o.data + "/var/core_new_" + o.name;
  std::error_code ec;
  fs::create_directories(o.data + "/var", ec);
  fs::remove_all(tmp, ec);
  if(!fs::create_directory(tmp, ec) || !atomic_write(tmp + "/core.json", text, &why)) return refuse(out, "cannot write " + tmp + " " + why);
  fs::rename(tmp, dir, ec);
  if(ec) return refuse(out, "cannot make " + dir + ": " + ec.message());
  out << "core " << o.name << " made from " << src << "\n  " << dir << "/core.json: " << model_name(c.cfg.model)
      << ", virtual, enabled false (it trades nothing yet)\n  next: edit it (the cockpit's Settings page, or a preset: osa core preset "
      << o.name << " --preset P), then enable it there. The manager picks it up by itself.\n";
  return 0;
}

int preset_save(const PresetOptions &o, const std::string &description, std::ostream &out) {
  if(!good_name(o.preset)) return refuse(out, "a preset's name is 2 to 40 of a-z 0-9 _, a letter first");
  J j;
  std::string why;
  if(!read_json(core_file(o.data, o.core), j, &why) || !j.is_object()) return refuse(out, core_file(o.data, o.core) + ": " + why);
  const std::string p = preset_path(o.data, o.preset);
  if(fs::exists(p)) return refuse(out, p + " is there already");
  J set = J::object();
  for(const char *k : {"settings", "hold", "ai", "memory"})
    if(j.contains(k)) set[k] = j[k];
  std::error_code ec;
  fs::create_directories(fs::path(p).parent_path(), ec);
  if(!atomic_write(p, J{{"schema", "core_preset/1"}, {"model", j.value("model", "")}, {"description", description}, {"set", set}}.dump(2) + "\n", &why))
    return refuse(out, why);
  out << "preset " << o.preset << " saved from " << o.core << ": " << p << "\n";
  return 0;
}

int preset(const PresetOptions &o, std::ostream &out) {
  if(!good_name(o.preset)) return refuse(out, "not a preset name: " + o.preset);
  J p, j;
  std::string why, text;
  const std::string pp = preset_path(o.data, o.preset), cp = core_file(o.data, o.core);
  if(!read_json(pp, p, &why)) {
    std::string known;
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(o.data + "/etc/core_presets", ec))
      if(e.path().extension() == ".json") known += (known.empty() ? "" : ", ") + e.path().stem().string();
    return refuse(out, "no preset " + o.preset + " (" + (known.empty() ? "none saved yet" : "known: " + known) + ")");
  }
  if(!p.is_object() || p.value("schema", "") != "core_preset/1" || !p.contains("set") || !p["set"].is_object())
    return refuse(out, pp + ": not a core_preset/1 file");
  if(!read_text(cp, text)) return refuse(out, "no core " + o.core);
  j = J::parse(text, nullptr, false);
  if(!j.is_object()) return refuse(out, cp + " is not valid JSON");
  if(production_core(o.data) == o.core) return refuse(out, o.core + " is the production core: a preset only goes on a development core");
  if(j.value("run_mode", "") != "virtual") return refuse(out, o.core + " is not virtual");
  if(p.value("model", "") != j.value("model", "")) return refuse(out, "the preset is for " + p.value("model", "") + ", " + o.core + " is " + j.value("model", ""));
  J next = j;
  for(auto it = p["set"].begin(); it != p["set"].end(); ++it) {
    static const std::vector<std::string> blocks = {"settings", "hold", "ai", "memory"};
    if(std::find(blocks.begin(), blocks.end(), it.key()) == blocks.end() || !it.value().is_object())
      return refuse(out, pp + ": set." + it.key() + ": only settings, hold, ai and memory");
    if(!next.contains(it.key())) next[it.key()] = J::object();
    next[it.key()].update(it.value());
  }
  std::vector<std::string> changes;
  diff(j, next, "", changes);
  const std::string body = next.dump(2) + "\n";
  CheckResult c = check_core_text(o.core, body);
  if(!c.ok) return refuse(out, "the loader refuses the result: " + join(c.errors, "; "));
  for(const std::string &l : changes) out << "  " << (o.apply ? "set " : "would set ") << l << "\n";
  if(changes.empty() || !o.apply) {
    out << cp << ": " << changes.size() << " change(s)" << (changes.empty() ? "" : " (nothing written: add --apply)") << "\n";
    return 0;
  }
  std::string t = cal::et_iso(o.now), stamp;
  for(char ch : t)
    if(ch >= '0' && ch <= '9') stamp += ch;
  const std::string bak = o.data + "/cores/" + o.core + "/var/core.json.before_preset_" + stamp;
  std::error_code ec;
  fs::create_directories(fs::path(bak).parent_path(), ec);
  if(!atomic_write(bak, text, &why)) return refuse(out, "cannot keep a copy of core.json: " + why);
  SaveResult s = save_core_text(o.data, o.core, body, text);
  if(!s.ok) return refuse(out, join(s.errors, "; "));
  out << cp << ": " << changes.size() << " change(s) written, used from the manager's next cycle\n  the file before: " << bak << "\n";
  return 0;
}

// ---- argv ----
namespace {
// --key VALUE and --flag words after argv[from]; false on anything else
bool options(int argc, char **argv, int from, const std::vector<std::string> &with_value, const std::vector<std::string> &bare,
             std::map<std::string, std::string> &opt, std::vector<std::string> &pos) {
  for(int i = from; i < argc; i++) {
    std::string a = argv[i];
    if(std::find(with_value.begin(), with_value.end(), a) != with_value.end()) {
      if(i + 1 >= argc) return false;
      opt[a] = argv[++i];
    } else if(std::find(bare.begin(), bare.end(), a) != bare.end()) opt[a] = "1";
    else if(a.rfind("--", 0) == 0) return false;
    else pos.push_back(a);
  }
  return true;
}
int usage(const char *text) {
  std::cerr << "usage: " << text << "\n";
  return 64;
}
Ts clock_now() { return static_cast<Ts>(std::time(nullptr)); }
}  // namespace

int main_status(int argc, char **argv) {
  std::map<std::string, std::string> opt;
  std::vector<std::string> pos;
  if(!options(argc, argv, 2, {"--core"}, {"--brief"}, opt, pos) || !pos.empty()) return usage("osa status [--core NAME] [--brief]");
  StatusOptions o;
  o.data = default_data_dir();
  o.core = opt["--core"];
  o.brief = opt.count("--brief") > 0;
  o.now = clock_now();
  return status(o, std::cout);
}

int main_core(int argc, char **argv) {
  std::map<std::string, std::string> opt;
  std::vector<std::string> pos;
  const std::string sub = argc > 2 ? argv[2] : "";
  if(sub == "create") {
    if(!options(argc, argv, 3, {"--from", "--description"}, {}, opt, pos) || pos.size() != 1 || opt["--from"].empty())
      return usage("osa core create NAME --from CORE [--description TEXT]");
    CreateOptions o;
    o.data = default_data_dir();
    o.repo = repo_dir();
    o.name = pos[0];
    o.from = opt["--from"];
    o.description = opt["--description"];
    o.now = clock_now();
    return create(o, std::cout);
  }
  PresetOptions o;
  o.data = default_data_dir();
  o.now = clock_now();
  if(sub == "preset") {
    if(!options(argc, argv, 3, {"--preset"}, {"--apply"}, opt, pos) || pos.size() != 1 || opt["--preset"].empty())
      return usage("osa core preset NAME --preset PRESET [--apply]");
    o.core = pos[0];
    o.preset = opt["--preset"];
    o.apply = opt.count("--apply") > 0;
    return preset(o, std::cout);
  }
  if(!options(argc, argv, 3, {"--from", "--description"}, {}, opt, pos) || pos.size() != 1 || opt["--from"].empty())
    return usage("osa core preset-save PRESET --from CORE [--description TEXT]");
  o.preset = pos[0];
  o.core = opt["--from"];
  return preset_save(o, opt["--description"], std::cout);
}

int main_journal(int argc, char **argv) {
  std::map<std::string, std::string> opt;
  std::vector<std::string> pos;
  cal::Date d;
  if(argc >= 3 && std::string(argv[2]) == "losses") {
    if(!options(argc, argv, 3, {"--day"}, {"--write"}, opt, pos) || !pos.empty() || (opt.count("--day") && !cal::parse_date(opt["--day"], d)))
      return usage("osa journal losses [--day YYYY-MM-DD] [--write]");
    LossOptions o;
    o.data = default_data_dir();
    o.day = opt.count("--day") ? opt["--day"] : cal::iso(cal::to_et(static_cast<Ts>(std::time(nullptr))).date);
    o.write = opt.count("--write") > 0;
    return loss_review(o, std::cout);
  }
  if(argc < 3 || std::string(argv[2]) != "export") return usage("osa journal export | losses (docs/core_admin.md)");
  if(!options(argc, argv, 3, {"--day", "--core", "--out"}, {"--packets"}, opt, pos) || !pos.empty() || !cal::parse_date(opt["--day"], d))
    return usage("osa journal export --day YYYY-MM-DD [--core NAME] [--packets] [--out DIR]");
  ExportOptions o;
  o.data = default_data_dir();
  o.day = opt["--day"];
  o.core = opt["--core"];
  o.out_dir = opt["--out"];
  o.packets = opt.count("--packets") > 0;
  return journal_export(o, std::cout);
}

}  // namespace osa::admin
